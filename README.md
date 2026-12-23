# Movie Magic: Smart Movie Ticket Booking System

> A cloud-native, full-stack movie ticket booking platform built with **Python Flask**, **Boto3**, **Amazon DynamoDB**, **Amazon SNS**, **Amazon EC2**, and **AWS IAM Roles (Instance Profiles)**.

---

## 1. Project Overview

**Movie Magic** eliminates long ticket queues, unclear seat availability, and delayed booking confirmations. Moviegoers can discover shows in their city, search and filter by genre/language/format, pick seats on a live interactive theatre map (Silver, Gold, and Platinum Recliner), apply promo codes, book tickets atomically, and receive instant confirmation emails via Amazon SNS—plus a scannable digital e-pass.

An integrated **Admin Command Center** enables theatre managers to perform full CRUD on movies and shows, monitor real-time occupancy and revenue KPIs, inspect all bookings, and audit Amazon SNS notification dispatches.

---

## 2. Problem Statement

Traditional movie ticket booking often means long queues, limited availability, and no clear confirmation of what was booked. Moviegoers need a fast and reliable way to find shows in their city, choose seats, and get instant confirmation, even during busy periods such as weekends and big releases. Movie Magic solves this with a cloud-based booking system that lets users register, search movies, select seats, and book tickets online—storing every booking securely in DynamoDB and sending confirmation emails through SNS, running on an EC2 instance secured with an IAM role.

---

## 3. Key Features

- **City-Aware Discovery:** Switch seamlessly between Mumbai, Bengaluru, Hyderabad, Delhi NCR, and Chennai with dynamic theatre & showtime filtering.
- **Featured Hero Carousel & Rich Catalog:** Live search, genre pills, language/format filters (2D, 3D, IMAX 3D, Dolby Atmos, 4DX), and sorting.
- **Interactive Live Seat Map:** Realistic curved screen layout with Silver (Regular), Gold (Executive), and Platinum Recliner (VIP) tiers and real-time Sold/Available status.
- **Atomic Seat Locking (Zero Double-Bookings):** Uses DynamoDB optimistic concurrency (`ConditionExpression` on `version`) in AWS mode and thread-safe atomic locking (`RLock`) in Local Demo Mode.
- **Promo Codes & Transparent Pricing:** Server-side validation for `MAGIC20`, `FIRST100`, and `WEEKEND50`, plus itemized convenience fees and discounts.
- **Digital E-Ticket Pass:** Printable confirmation ticket with deterministic SVG QR code, booking ID, seat list, and embedded SNS dispatch receipt.
- **Booking Management & Instant Cancellation:** Users can view booking history and cancel confirmed tickets, automatically releasing seats and triggering an SNS cancellation email.
- **Admin Command Center (`/admin`):** KPI overview (revenue, tickets sold, occupancy, SNS alerts), Movie CRUD, Show Scheduling CRUD, Bookings audit table, SNS notification logs, and runtime AWS health diagnostics.
- **Dual-Mode Persistence:** Runs seamlessly out-of-the-box in **Local Demo Mode** (`instance/demo_data.json` + simulated SNS) and switches cleanly to **AWS Cloud Mode** (DynamoDB + SNS via IAM Role) with zero code changes.

---

## 4. Technology Stack

| Layer | Technology |
| :--- | :--- |
| **Backend** | Python 3, Flask 3.1, Werkzeug Security, Gunicorn |
| **AWS SDK** | Boto3 / Botocore (default credential chain) |
| **Frontend** | HTML5, CSS3 (responsive dark cinema UI), Vanilla JavaScript |
| **Cloud Database** | Amazon DynamoDB (on-demand PAY_PER_REQUEST) |
| **Notifications** | Amazon SNS (email confirmation, cancellation, welcome alerts) |
| **Cloud Hosting** | Amazon EC2 (Linux) |
| **Access Management** | AWS IAM Role & EC2 Instance Profile (least-privilege) |
| **Local Demo Storage** | Persistent JSON (`instance/demo_data.json`) |

---

## 5. Project Folder Structure

```text
movie-magic/
├── app.py                        # Single-file Flask backend, REST APIs, Boto3 AWS & Local repositories
├── requirements.txt              # Python dependencies
├── iam_policy.json               # Least-privilege IAM policy for EC2 Instance Profile
├── .env.example                  # Non-secret environment variable template
├── .gitignore
├── README.md                     # Architecture, setup, DynamoDB, SNS, IAM & EC2 deployment guide
│
├── templates/
│   ├── base.html                 # Shared responsive navbar, city picker, mode badge, footer
│   ├── index.html                # Hero showcase, Now Showing, Promo Offers, Coming Soon
│   ├── movies.html               # Full catalog with live search, filters & sorting
│   ├── movie_detail.html         # Movie banner, date tabs & city theatre showtimes
│   ├── seat_selection.html       # Interactive Silver/Gold/Platinum seat map & checkout summary
│   ├── booking_confirmation.html # Digital e-ticket pass, QR code & SNS receipt
│   ├── my_bookings.html          # User booking history & one-click cancellation
│   ├── auth.html                 # Split-screen Sign In & Registration with demo helpers
│   └── admin.html                # Admin Command Center (CRUD, KPIs, Bookings, SNS Logs)
│
├── static/
│   ├── css/style.css             # Complete responsive cinema design system
│   ├── js/script.js              # API wrapper, toasts, city selector & search helpers
│   └── images/                   # Custom generated movie poster artwork
│       ├── astral_horizon.jpg
│       ├── shadow_protocol.jpg
│       ├── monsoon_melodies.jpg
│       ├── last_archivist.jpg
│       ├── skyward.jpg
│       └── velvet_thunder.jpg
│
└── instance/
    └── demo_data.json            # Auto-created persistent local demo database
```

---

## 6. Application Architecture

```text
[ Moviegoer / Admin Browser ]
              |
              v  (HTTPS / HTTP)
   [ Amazon EC2 Instance ]
   - Gunicorn + Flask (app.py)
   - Attached IAM Role (MovieMagicEC2Role)
   - Boto3 Default Credential Chain (NO hardcoded keys)
        |                     |
        v                     v
[ Amazon DynamoDB ]     [ Amazon SNS Topic ]
- MovieMagicUsers       - Booking Confirmed Email
- MovieMagicMovies      - Booking Cancelled Email
- MovieMagicShows       - Welcome Registration Email
- MovieMagicBookings
- MovieMagicNotifications
```

In **Local Demo Mode**, `LocalJSONRepository` replaces DynamoDB with atomic temp-file writes to `instance/demo_data.json` and logs every formatted SNS email payload for inspection inside the confirmation page and `/admin` SNS Logs tab.

---

## 7. DynamoDB Table Design & Creation Instructions

| Table Name (Env Var) | Partition Key | Type | Purpose |
| :--- | :--- | :--- | :--- |
| `MovieMagicUsers` (`DYNAMODB_USERS_TABLE`) | `user_id` | String | Registered customers & admins (password hashes, city, role) |
| `MovieMagicMovies` (`DYNAMODB_MOVIES_TABLE`) | `movie_id` | String | Movie metadata, genres, formats, ratings, status, pricing |
| `MovieMagicShows` (`DYNAMODB_SHOWS_TABLE`) | `show_id` | String | Theatre showtimes, `booked_seats`, tier prices, `version` for optimistic locking |
| `MovieMagicBookings` (`DYNAMODB_BOOKINGS_TABLE`) | `booking_id` | String | Confirmed/cancelled bookings, pricing breakdown, `sns_status`, `sns_message_id` |
| `MovieMagicNotifications` (`DYNAMODB_NOTIFICATIONS_TABLE`) | `notification_id` | String | Audit log of dispatched SNS events |

### Create Tables via AWS CLI

```bash
REGION="ap-south-1"

for TABLE in \
  "MovieMagicUsers:user_id" \
  "MovieMagicMovies:movie_id" \
  "MovieMagicShows:show_id" \
  "MovieMagicBookings:booking_id" \
  "MovieMagicNotifications:notification_id"
do
  NAME="${TABLE%%:*}"
  PK="${TABLE##*:}"
  aws dynamodb create-table \
    --region "$REGION" \
    --table-name "$NAME" \
    --attribute-definitions AttributeName="$PK",AttributeType=S \
    --key-schema AttributeName="$PK",KeyType=HASH \
    --billing-mode PAY_PER_REQUEST
done
```

---

## 8. IAM Role & Permission Requirements

Movie Magic follows **strict AWS security best practices**:
- Zero hardcoded AWS access keys or secret keys anywhere in code or frontend.
- Authenticates on EC2 exclusively via an **IAM Role + EC2 Instance Profile**.

### Steps:
1. Open **IAM Console → Policies → Create Policy → JSON**.
2. Paste the contents of [`iam_policy.json`](./iam_policy.json) and replace `<ACCOUNT_ID>` with your 12-digit AWS account ID (and adjust the region if not `ap-south-1`).
3. Name the policy `MovieMagicLeastPrivilegePolicy`.
4. Open **IAM Console → Roles → Create Role → AWS Service → EC2**.
5. Attach `MovieMagicLeastPrivilegePolicy` and name the role `MovieMagicEC2Role`.
6. Attach `MovieMagicEC2Role` to your EC2 instance (**Actions → Security → Modify IAM role**).

---

## 9. Amazon SNS Topic Configuration

```bash
REGION="ap-south-1"

# 1. Create the SNS topic
aws sns create-topic --region "$REGION" --name MovieMagicNotifications

# 2. Subscribe an email address (confirm via the verification email sent by AWS)
aws sns subscribe \
  --region "$REGION" \
  --topic-arn "arn:aws:sns:${REGION}:<ACCOUNT_ID>:MovieMagicNotifications" \
  --protocol email \
  --notification-endpoint "your-email@example.com"
```

Set the resulting Topic ARN in your EC2 environment variable `SNS_TOPIC_ARN`.

---

## 10. Local Installation Instructions

### Windows (PowerShell)
```powershell
cd movie-magic
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### Linux / macOS
```bash
cd movie-magic
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

---

## 11. Running the Application Locally

```powershell
python app.py
```

Open **http://127.0.0.1:5000** in your browser.

### Demo Accounts (Local Demo Mode)
- **Customer:** `arjun@moviemagic.demo` / `Movie@123`
- **Admin:** `admin@moviemagic.demo` / `Admin@123`

### Demo Promo Codes
- `MAGIC20` — 20% off ticket subtotal (up to ₹150)
- `FIRST100` — Flat ₹100 off on ₹350+
- `WEEKEND50` — Flat ₹50 off on 2+ seats

---

## 12. Environment Variable Configuration

Copy `.env.example` to `.env` (or export variables directly in your systemd unit on EC2):

| Variable | Default | Description |
| :--- | :--- | :--- |
| `APP_MODE` | `local` | `local`, `aws`, or `auto` |
| `USE_AWS` | `false` | Used when `APP_MODE=auto` |
| `FLASK_SECRET_KEY` | generated | Strong random secret for Flask sessions |
| `HOST` | `127.0.0.1` | Bind host (`0.0.0.0` behind Nginx/ALB on EC2) |
| `PORT` | `5000` | Application port |
| `AWS_REGION` | `ap-south-1` | AWS region for DynamoDB and SNS |
| `DYNAMODB_USERS_TABLE` | `MovieMagicUsers` | Users table name |
| `DYNAMODB_MOVIES_TABLE` | `MovieMagicMovies` | Movies table name |
| `DYNAMODB_SHOWS_TABLE` | `MovieMagicShows` | Shows table name |
| `DYNAMODB_BOOKINGS_TABLE` | `MovieMagicBookings` | Bookings table name |
| `DYNAMODB_NOTIFICATIONS_TABLE` | `MovieMagicNotifications` | Optional notification audit table |
| `SNS_TOPIC_ARN` | *(empty)* | Full Amazon SNS Topic ARN |

> **Never** set `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY` in `.env` or source code.

---

## 13. Amazon EC2 Deployment Steps

1. **Launch EC2:** Amazon Linux 2023 or Ubuntu 22.04 (`t3.micro` / `t2.micro`).
2. **Attach IAM Role:** Attach `MovieMagicEC2Role` instance profile during launch or after launch.
3. **Security Group Inbound Rules:** Allow SSH (`22` from your IP) and HTTP (`80`, or `5000` for direct testing).
4. **Install & Clone:**
   ```bash
   sudo dnf update -y && sudo dnf install -y python3 python3-pip git   # Amazon Linux 2023
   git clone <your-repo-url> movie-magic && cd movie-magic
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
5. **Configure Environment (non-secret values only):**
   ```bash
   export APP_MODE=aws
   export AWS_REGION=ap-south-1
   export FLASK_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
   export SNS_TOPIC_ARN="arn:aws:sns:ap-south-1:<ACCOUNT_ID>:MovieMagicNotifications"
   ```
6. **Seed DynamoDB Once:**
   ```bash
   python app.py --seed-aws
   ```
7. **Run with Gunicorn:**
   ```bash
   gunicorn --workers 3 --bind 0.0.0.0:5000 app:app
   ```
   *(For production persistence, configure a `systemd` service unit and place Nginx on port 80 proxying to `127.0.0.1:5000`.)*

---

## 14. Testing Instructions

Verified workflows in Local Demo Mode:
- Homepage, catalog, movie detail, seat map, auth, booking confirmation, my bookings, and admin routes return HTTP 200.
- Full end-to-end flow: Register → Login → Search/Filter Movies → Select Date & City → Select Seats → Validate Promo Code → Confirm Booking → Verify Ticket & SNS Simulation → Cancel Booking → Verify Seats Released → Verify Data Persists Across Restarts.
- Conflict testing: Attempting to double-book an already reserved seat returns HTTP `409 Conflict`.
- Admin CRUD: Create, edit, and delete movies & schedule/remove shows.
- Note: Real AWS DynamoDB/SNS execution requires live AWS tables, an SNS topic subscription, and an EC2 IAM role; those integrations are implemented and ready for deployment but must be tested in your AWS account.
