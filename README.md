# Compressed Air Leak Detection on AWS

[![CI](https://github.com/Ihab133/compressed-air-leak-detection/actions/workflows/ci.yml/badge.svg)](https://github.com/Ihab133/compressed-air-leak-detection/actions/workflows/ci.yml)

A cloud pipeline that watches an industrial air compressor and raises an alarm when the machine shows the pattern of a **compressed air leak**. It is validated on **real sensor data** from a metro train compressor (MetroPT-3), replayed into AWS IoT Core. When the alarm turns on, the operator gets an **email**.

![Dashboard](docs/dashboard.png)

**Stack:** AWS IoT Core (MQTT over TLS), AWS Lambda, Amazon DynamoDB, Amazon S3, Amazon SNS, API Gateway, Python, Terraform, GitHub Actions, Docker, plain HTML dashboard.

---

## 1. The problem

Compressed air is one of the most expensive forms of energy in a factory. It is used to drive tools, move parts and run valves. A **leak** is a small hole or a bad fitting that lets air escape all day.

- The US Department of Energy states that leaks can waste as much as **20 to 30 percent of a compressor's output**. [(DOE fact sheet, via NREL)](https://nrel.gov/docs/fy01osti/28008.pdf)
- The Compressed Air Challenge adds that a well-maintained system should lose less than 10 percent, while a poorly maintained one can lose 20 to 30 percent. [(Fact sheet 7)](https://www.compressedairchallenge.org/data/sites/1/media/library/factsheets2026/fact-sheet-7-compressed-air-system-leaks_updated2026.pdf)

Leaks are hard to notice. They make no big noise and nothing stops working. The compressor just quietly works harder, wastes electricity and wears out faster. Many plants find leaks only during occasional manual inspections with ultrasonic equipment.

**The question this project answers:** can we notice a leak automatically, from the data a compressor already produces, and tell a person in time?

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

![Architecture](docs/architecture3.png)

1. **Replay script** (`simulator/replay_metropt.py`) reads the real CSV and publishes each row as an MQTT message to AWS IoT Core over TLS, at an accelerated speed.
2. **AWS IoT Core** receives the messages on `factory/compressors/+` and applies four rules:
   - save every message as a JSON file in **S3** (a raw data archive)
   - keep the latest reading per compressor in **DynamoDB** (the status table)
   - `detect_idle_leak`: for the simulated compressors, flag air flowing while production is idle
   - `detect_not_resting`: send real-data messages to the **detector Lambda**
3. **Detector Lambda** (`lambda/leak_detector.py`) keeps a 3-hour rolling window (see below), writes an alert to the alerts table and publishes one message to **Amazon SNS** when the rule fires.
4. **Amazon SNS** sends that message as an **email** to the operator.
5. **API Lambda + API Gateway** (`lambda/leak_api.py`) serve `GET /compressors` and `GET /alerts`.
6. **Dashboard** (`dashboard/index.html`) shows one card per compressor, turns red when the alarm is on, and lists the latest alerts.

### Why a Lambda for the detector

IoT Core rules can filter and route single messages, but they cannot compute "the share of time off over the last 3 hours". That needs memory across many messages.

The Lambda stores counts in a DynamoDB table (the detector state table) in **5-minute buckets**: how many readings arrived and how many had the motor off. For every new message it:

1. adds the reading to its bucket with an atomic update (safe if several messages arrive at once),
2. reads the last 36 buckets (3 hours),
3. judges the window only if at least 90 percent of the expected readings are present,
4. raises the alarm if the off share is below 5 percent, and clears it above 10 percent (a gap between the two avoids flickering).

The alarm flag lives in a special row in the same table and is switched with a conditional update, so **one alert is written per leak**, not one per message.

### Email alerts

When the alarm turns on, the detector publishes one message to an Amazon SNS topic (`leak-alerts`). SNS delivers it as an email to the subscribed address.

- **One email per leak.** The conditional write on the alarm flag means a leak that is still ongoing cannot send a second email. A new email is only possible after the alarm has cleared.
- **The detector never breaks because of email.** If SNS fails, the error is logged and the alert is still saved in the alerts table.
- **Least privilege.** The detector role may publish to this one topic only.
- **No address in the code.** The address is a Terraform variable (`alert_email`) stored in a git-ignored `terraform.tfvars` file.
- **Confirmation needed.** After `terraform apply`, AWS sends a confirmation email. The subscription only works after you click the link in it.

![Leak alarm email](docs/email-alert.png)

## 5. Infrastructure as code (Terraform)

Everything in AWS is described in `infra/main.tf` and created with Terraform: the three DynamoDB tables, the S3 bucket, the IAM roles with least-privilege policies, both Lambda functions, the four IoT rules, the API Gateway, the IoT policy and Thing, and the SNS topic with its email subscription. That is **N resources**.

The project was first built by hand in the AWS console to explore the services. It was then **recreated from scratch with Terraform** (the hand-made resources were deleted).

- **Tested rebuild:** `terraform destroy` followed by `terraform apply` brought the whole system back in about **X minutes**, and the dashboard worked again after a replay.
- **Secrets stay out:** the device certificate is not created by Terraform, so its private key never enters the state file. Only its ARN is passed in as a variable.
- **Git-ignored:** the state, `*.tfvars`, the Lambda zip files and all certificates.

## 6. Testing and continuous integration

- **9 unit tests** (`tests/test_leak_detector.py`) check the detector without AWS, using an in-memory fake of the database. They cover: no judgement before enough data, healthy compressors never alarm, a leak raises exactly one alert, the first alarm comes after exactly 972 readings, the alarm clears and a second leak raises a second alert, the 1 A on/off threshold, separate compressors, and gaps that prevent a judgement.
- **GitHub Actions** (`.github/workflows/ci.yml`) runs on every push and pull request:
  1. the unit tests (Python 3.12),
  2. `terraform fmt -check`, `terraform init -backend=false` and `terraform validate`.
- The pipeline has **no AWS credentials**, so it cannot change the cloud. Automatic deployment is on the roadmap.
- The email path is checked by hand, not in the unit tests.

Run the tests yourself:

```bash
pip install -r requirements-dev.txt
python3 -m pytest tests
```

## 7. Results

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
- An end-to-end test on AWS replayed 5 Jun 2020 06:00 to 14:00. It produced exactly one alert for `metro1` and exactly one email.

![Leak alert in DynamoDB](docs/leak-alert-metro1.png)

### Honest limits

- The threshold and window were **tuned on the same four events** they are tested on, so the numbers are a best case, not a proven accuracy.
- One compressor, one train, four leaks: too little to claim the rule works on other machines.
- Hours with fewer than 300 of the expected 360 readings are skipped, because the data has gaps.
- About six further alarm episodes (for example 12 Mar, 28 to 29 Mar, 13 to 14 May) have no matching entry in the report. They may be heavy use or unreported problems. We cannot tell.
- The data is **replayed history**, not a live machine.

## 8. Repository layout

```
simulator/    replay_metropt.py (real data), simulator.py (simulated demo)
lambda/       leak_detector.py, leak_api.py
dashboard/    index.html
infra/        main.tf (all AWS resources as Terraform)
tests/        unit tests for the detector
.github/      GitHub Actions workflow (ci.yml)
Dockerfile    container image for the replay script
docs/         architecture diagram and screenshots
certs/        device certificates (git-ignored, never commit)
data/         MetroPT-3 CSV (git-ignored)
```

The original simulator (`simulator/simulator.py`, compressors C1 to C3 with a rule for idle air flow) is kept as a demo. The real-data path is the main result.

## 9. Run it yourself

You need an AWS account, Terraform, Python 3 and an IoT device certificate.

**1. Create the device certificate** (once, outside Terraform, so the private key never enters the state):

```bash
aws iot create-keys-and-certificate --set-as-active \
  --certificate-pem-outfile certs/device.pem.crt \
  --public-key-outfile certs/public.pem.key \
  --private-key-outfile certs/private.pem.key
```

Also download the Amazon root CA into `certs/`. Note the `certificateArn` in the output.

**2. Build the cloud with Terraform:**

```bash
cd infra
cat > terraform.tfvars <<'EOF'
certificate_arn = "arn:aws:iot:REGION:ACCOUNT_ID:cert/YOUR_CERT_ID"
alert_email     = "you@example.com"
EOF
terraform init
terraform apply
```

Open the email from AWS and click **Confirm subscription**. Without this click, no alarm emails are sent. Terraform prints `api_url`: put it into the `API_URL` constant in `dashboard/index.html`.

**3. Put the dataset at `data/metropt3.csv`** and replay the 5 June 2020 leak (8 hours of data):

```bash
pip install -r simulator/requirements.txt
python3 simulator/replay_metropt.py \
  --start "2020-06-05 06:00:00" --end "2020-06-05 14:00:00" \
  --endpoint <your-iot-endpoint>.iot.<region>.amazonaws.com
```

Useful options: `--speed` (default 300, about 30 messages per second), `--id` (compressor name, default `metro1`) and `--dry-run` (print messages without sending).

**Or run the replay in Docker** (no Python setup needed):

```bash
docker build -t leak-replay .
docker run --rm -v "$PWD/certs:/app/certs:ro" -v "$PWD/data:/app/data:ro" leak-replay \
  --start "2020-06-05 06:00:00" --end "2020-06-05 14:00:00" \
  --endpoint <your-iot-endpoint>.iot.<region>.amazonaws.com
```

The certificates and data are mounted at run time and never copied into the image.

After about 3 hours of replayed data inside a leak window, the `metro1` card on the dashboard turns red, an alert appears in the table and an email arrives.

## 10. Security notes

- Device certificates, keys, Terraform state, `*.tfvars` and the dataset are git-ignored and must never be committed.
- The detector and API Lambdas each have their own IAM role with only the permissions they need. The detector may publish to one SNS topic only.
- The S3 bucket blocks all public access.
- The API currently has **no authentication** and the IoT policy is broader than it needs to be. Both are demo shortcuts and are on the roadmap.

## 11. How this was built

1. Built a first version by hand in the AWS console to learn the services (IoT Core, Lambda, DynamoDB, API Gateway).
2. Looked for real data and found MetroPT-3, because a project on mocked data proves little.
3. Studied the data offline in Python and chose a simple, explainable rule over a machine learning model, because the model was not better.
4. Moved the detector into AWS with a rolling window and an alarm state.
5. Recreated everything with Terraform and proved it with a destroy and rebuild.
6. Added unit tests, continuous integration and a Docker image for the replay.
7. Added email alerts through SNS.

## 12. Roadmap

- [x] Real-data replay and 3-hour rest-time detector on AWS
- [x] Alarm state in the API and a red alarm card on the dashboard
- [x] Terraform for all resources, with a tested rebuild
- [x] Least-privilege IAM roles for the Lambdas
- [x] Unit tests and GitHub Actions continuous integration
- [x] Docker image for the replay script
- [x] Email alert through Amazon SNS when the alarm turns on
- [ ] Automatic deployment from GitHub Actions to AWS (OIDC, no stored keys)
- [ ] CloudWatch alarms for the Lambdas themselves
- [ ] Fairer evaluation: tune on three leaks, test on the fourth, report precision and recall
- [ ] API authentication and a tighter IoT policy
- [ ] React dashboard with charts of motor current and oil temperature

