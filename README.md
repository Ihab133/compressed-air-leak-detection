# Compressed Air Leak Detection on AWS

![CI](https://github.com/Ihab133/compressed-air-leak-detection/actions/workflows/ci.yml/badge.svg)

A cloud pipeline that watches an industrial air compressor and raises an alarm when the machine shows the pattern of a **compressed air leak**. It is validated on **real sensor data** from a metro train compressor (MetroPT-3), replayed into AWS IoT Core.

![Dashboard](docs/dashboard.png)

**Stack:** AWS IoT Core (MQTT over TLS), AWS Lambda, Amazon DynamoDB, Amazon S3, API Gateway, Python, Terraform, Docker, GitHub Actions, plain HTML dashboard.

---

## 1. The problem

Compressed air is one of the most expensive forms of energy in a factory. It is used to drive tools, move parts and run valves. A **leak** is a small hole or a bad fitting that lets air escape all day.

- The US Department of Energy states that leaks can waste as much as **20 to 30 percent of a compressor's output**. [(DOE fact sheet, via NREL)](https://nrel.gov/docs/fy01osti/28008.pdf)
- The Compressed Air Challenge adds that a well-maintained system should lose less than 10 percent, while a poorly maintained one can lose 20 to 30 percent. [(Fact sheet 7)](https://www.compressedairchallenge.org/data/sites/1/media/library/factsheets2026/fact-sheet-7-compressed-air-system-leaks_updated2026.pdf)

Leaks are hard to notice. They make no big noise and nothing stops working. The compressor just quietly works harder, wastes electricity and wears out faster. Many plants find leaks only during occasional manual inspections with ultrasonic equipment.

**The question this project answers:** can we notice a leak automatically, from the data a compressor already produces, and send an alarm in the cloud?

## 2. The key idea

A healthy compressor does not run all the time. It fills the air tank, then **switches off and rests** until the pressure drops. A leak keeps draining the tank, so the compressor has to start again and again, and it **stops resting**.

So instead of measuring the leak directly, we watch how much the compressor rests:

> If the motor was switched off less than **5 percent** of the last **3 hours**, raise a "not resting" alarm.

In the real data, healthy periods have the motor off about **55 percent** of the time. During the leaks this share falls toward 0 percent, and the oil is also warmer (about 75 °C against about 63 °C).

This is deliberately a simple, explainable rule. An operator can understand why the alarm fired.

## 3. The data (real, not mocked)

We use the **MetroPT-3** dataset from the UCI Machine Learning Repository, licensed **CC BY 4.0**.

- Source: <https://archive.ics.uci.edu/dataset/791/metropt+3+dataset> (DOI: <https://doi.org/10.24432/C5VW3R>)
- Citation: Davari, N., Veloso, B., Ribeiro, R., Gama, J. (2023). *MetroPT-3 Dataset.* UCI Machine Learning Repository.
- Origin: the Air Production Unit (APU) compressor of a metro train, February to August 2020.
- Size: 1,516,948 rows with 15 sensor signals. The file we use has one row every 10 seconds.
- Ground truth: the operating company's failure report lists **4 air leaks**:

| # | Start | End |
|---|-------|-----|
| 1 | 18 Apr 2020 00:00 | 18 Apr 2020 23:59 |
| 2 | 29 May 2020 23:30 | 30 May 2020 06:00 |
| 3 | 5 Jun 2020 10:00 | 7 Jun 2020 14:30 |
| 4 | 15 Jul 2020 14:30 | 15 Jul 2020 19:00 |

### Sensors

7 analogue and 8 digital signals. The ones that matter most for this project are in bold.

| Signal | Meaning |
|--------|---------|
| TP2 | Pressure on the compressor (bar) |
| TP3 | Pressure at the pneumatic panel (bar) |
| DV_pressure | Pressure drop when the air towers discharge (bar) |
| **Reservoirs** | Pressure in the air tank (bar) |
| **Oil_temperature** | Oil temperature (°C) |
| **Motor_current** | Motor current (A): about 0 off, 4 running unloaded, 7 under load, 9 starting |
| COMP | Air intake valve signal |
| DV_eletric | Compressor outlet valve signal |
| Towers | Which air-drying tower is active |
| MPG | Starts the compressor under load when pressure falls below 8.2 bar |
| LPS | Activates when pressure falls below 7 bar |
| Pressure_switch | Detects discharge on the air-drying towers |
| Oil_level | Oil level switch |
| Caudal_impulses | Pulse counter from the flow meter |
| H1 | Not used (its description differs between the dataset documents) |

The data is **not stored in this repository**. Download it from the link above and place the CSV at `data/metropt3.csv` (this folder is git-ignored).

## 4. Architecture

![Architecture](docs/architecture-2.png)

1. **Replay script** (`simulator/replay_metropt.py`) reads the real CSV and publishes each row as an MQTT message to AWS IoT Core over TLS, at an accelerated speed. It can run directly with Python or inside a Docker container.
2. **AWS IoT Core** receives the messages on `factory/compressors/+` and applies four rules:
   - save every message as a JSON file in **S3** (a raw data archive)
   - keep the latest reading per compressor in **DynamoDB** (`compressor_status`)
   - `detect_idle_leak`: for the simulated compressors, flag air flowing while production is idle
   - `detect_not_resting`: send real-data messages to the **detector Lambda**
3. **Detector Lambda** (`lambda/leak_detector.py`) keeps a 3-hour rolling window (see below) and writes an alert to `leak_alerts` when the rule fires.
4. **API Lambda + API Gateway** (`lambda/leak_api.py`) serve `GET /compressors` and `GET /alerts`.
5. **Dashboard** (`dashboard/index.html`) shows one card per compressor, turns red when the alarm is on, and lists the latest alerts.

### Why a Lambda for the detector

IoT Core rules can filter and route single messages, but they cannot compute "the share of time off over the last 3 hours". That needs memory across many messages.

The Lambda stores counts in a DynamoDB table (`detector_state`) in **5-minute buckets**: how many readings arrived and how many had the motor off. For every new message it:

1. adds the reading to its bucket with an atomic update (safe if several messages arrive at once),
2. reads the last 36 buckets (3 hours),
3. judges the window only if at least 90 percent of the expected readings are present,
4. raises the alarm if the off share is below 5 percent, and clears it above 10 percent (a gap between the two avoids flickering).

The alarm flag lives in a special row in the same table and is switched with a conditional update, so **one alert is written per leak**, not one per message.

## Infrastructure as Code

The whole AWS system is defined in Terraform (`infra/main.tf`): tables, S3 bucket, IAM roles with least-privilege permissions, both Lambdas, the four IoT rules, the IoT Thing and policy, and the API Gateway. Nothing in the deployed system was created by clicking.

- **One command builds everything:** `terraform apply` creates all N resources from scratch in about X minutes.
- **One command removes everything:** `terraform destroy`. The destroy and rebuild cycle was tested end to end.
- **Drift is visible:** a setting changed by hand in the console shows up in `terraform plan` and can be reverted with `apply`.
- **Least privilege:** each Lambda has its own small IAM role, and the device policy only allows connecting and publishing to `factory/compressors/*`.
- **Not managed by Terraform:** the device certificate. It is created once by hand, so that its private key never ends up in the Terraform state. Terraform only attaches the policy and the Thing to it.

## Testing and continuous integration

**Unit tests** (`tests/test_leak_detector.py`, run with `pytest`) check the detector logic with generated compressor data and an in-memory replacement for DynamoDB, so they need no AWS account and no dataset. They cover: messages without motor current are skipped, no judgement without enough data, a healthy compressor never alarms, a leaking compressor raises exactly one alert after about 2.7 hours, the alarm clears after a repair and a second leak raises a second alert, the 1 A threshold, separate compressors, and gaps in the data.

**GitHub Actions** (`.github/workflows/ci.yml`) runs on every push and pull request, in two independent jobs:

- **Unit tests:** installs the dev tools and runs `pytest`.
- **Terraform checks:** `terraform fmt -check` and `terraform validate`. This job needs no AWS access.

This is continuous **integration**. Automatic **deployment** to AWS is not set up yet and is on the roadmap.

## 5. Results

The detector was first tested offline in Python on the full dataset (train period before 13 Apr 2020, test period 13 Apr to 1 Sep, 141 days), then run through AWS.

| Method | Leaks found | Extra alarm episodes |
|--------|-------------|----------------------|
| Rest-time rule, 1 hour window | 4 of 4 | 4 |
| **Rest-time rule, 3 hour window (chosen)** | **4 of 4** | **2** |
| Rest-time rule, 6 hour window | 4 of 4 | 3 |
| Rest-time rule, 12 hour window | 3 of 4 | n/a |
| Isolation Forest, 2 percent threshold | 4 of 4 | 5 |
| Isolation Forest, 5 percent threshold | 4 of 4 | 22 |

(Extra alarm counts for the offline comparison use hourly features. The chosen detector uses the exact bucketed window described above.)

- The alarm fires about **2.6 to 3.1 hours after the reported start** for leaks 1 to 3. For leak 4 it fires about 12 hours **before** the reported start, so the report may have been written late.
- The Isolation Forest, an unsupervised anomaly detector, did **not** beat the simple rule, so the rule was kept.
- An end-to-end test on AWS replayed 5 Jun 2020 06:00 to 14:00 and produced exactly one alert for `metro1`.

![Leak alert in DynamoDB](docs/leak-alert-metro1.png)

### Honest limits

- The threshold and window were **tuned on the same four events** they are tested on, so the numbers are a best case, not a proven accuracy.
- One compressor, one train, four leaks: too little to claim the rule works on other machines.
- Hours with fewer than 300 of the expected 360 readings are skipped, because the data has gaps.
- About six further alarm episodes (for example 12 Mar, 28 to 29 Mar, 13 to 14 May) have no matching entry in the report. They may be heavy use or unreported problems. We cannot tell.
- The data is **replayed history**, not a live machine.

## 6. Repository layout

```
.github/workflows/   ci.yml (GitHub Actions)
simulator/           replay_metropt.py (real data), simulator.py (simulated demo)
lambda/              leak_detector.py, leak_api.py
dashboard/           index.html
infra/               main.tf (Terraform for the whole system)
tests/               test_leak_detector.py
docs/                architecture diagram and screenshots
Dockerfile           image for the replay script
requirements-dev.txt tools for the tests
certs/               device certificates (git-ignored, never commit)
data/                MetroPT-3 CSV (git-ignored)
```

The original simulator (`simulator/simulator.py`, compressors C1 to C3 with a rule for idle air flow) is kept as a demo. The real-data path is the main result.

## 7. Run it yourself

You need an AWS account, Terraform, the AWS CLI and Python 3 (or Docker for the replay).

**1. Create a device certificate once** in AWS IoT Core (auto-generate it), download the certificate, the private key and the Amazon root CA into `certs/`, and note the certificate ARN.

**2. Deploy the infrastructure:**

```bash
cd infra
echo 'certificate_arn = "<your certificate ARN>"' > terraform.tfvars
terraform init
terraform apply
terraform output api_url
```

**3. Replay the 5 June 2020 leak** (8 hours of real data):

```bash
pip install paho-mqtt
python3 simulator/replay_metropt.py \
  --start "2020-06-05 06:00:00" --end "2020-06-05 14:00:00" \
  --endpoint <your-iot-endpoint>.iot.<region>.amazonaws.com
```

Useful options: `--speed` (default 300, about 30 messages per second), `--id` (compressor name, default `metro1`) and `--dry-run`.

**Alternative: run the replay in Docker** (no Python needed):

```bash
docker build -t leak-replay .
docker run --rm \
  -v "$PWD/certs:/app/certs:ro" \
  -v "$PWD/data:/app/data:ro" \
  leak-replay \
  --start "2020-06-05 06:00:00" --end "2020-06-05 14:00:00" \
  --endpoint <your-iot-endpoint>.iot.<region>.amazonaws.com
```

The certificates and the dataset are mounted read-only and are never stored in the image.

**4. Open the dashboard:** set `API_URL` in `dashboard/index.html` to the `api_url` from step 2 (no slash at the end) and open the file in a browser. After the replay passes about 3 hours of leak data, the `metro1` card turns red and an alert appears in the table.

**5. Run the tests:**

```bash
pip install -r requirements-dev.txt
python3 -m pytest tests
```

Download the dataset yourself from the link in section 3 and place it at `data/metropt3.csv`.

## 8. Security notes

- Device certificates and keys are git-ignored and must never be committed. The same goes for `terraform.tfvars` and the Terraform state.
- Certificates and data are never baked into the Docker image. A `.dockerignore` keeps them out, and they are mounted read-only at run time.
- The S3 bucket blocks all public access.
- The IoT policy is least-privilege: the device can only connect and publish to `factory/compressors/*`.
- Each Lambda has its own IAM role with only the permissions it needs.
- The CI pipeline has no AWS credentials and cannot change the deployed system.
- The API currently has **no authentication**. This is a demo shortcut and is on the roadmap.

## How this was built

I first explored the AWS services by hand in the console (IoT Core, Lambda, DynamoDB, API Gateway, S3) with simulated data, to understand how they fit together. Then I replaced the simulated data with the real MetroPT-3 dataset and rebuilt the whole system in Terraform, deleting the hand-made version afterwards. The commit history shows both stages.

## 9. Roadmap

- [x] Real-data replay and 3-hour rest-time detector on AWS
- [x] Alarm state in the API and a red alarm card on the dashboard
- [x] Terraform for all resources, with a tested destroy and rebuild
- [x] Least-privilege IAM roles and IoT policy
- [x] Unit tests for the detector
- [x] Continuous integration with GitHub Actions (tests and Terraform checks)
- [x] Docker image for the replay script
- [ ] Amazon ECR and the detector Lambda as a container image
- [ ] Automatic deployment from GitHub Actions to AWS (OIDC, no stored keys)
- [ ] Regression test on small slices of the real data
- [ ] Fairer evaluation: tune on three leaks, test on the fourth, report precision and recall
- [ ] CloudWatch alarms and an email notification when the leak alarm turns on (Amazon SNS)
- [ ] API authentication
- [ ] React dashboard with charts of motor current and oil temperature
