# Travel Go — Cloud-Based Travel Booking Platform

A full-stack, AWS-integrated travel booking platform for discovering and booking **flights**, **boutique hotels**, and **curated vacation packages**. Built with **Python (Flask)** in a single backend file (`app.py`), **Boto3**, **Amazon DynamoDB**, **Amazon SNS**, **AWS IAM Roles**, and **Amazon EC2**, with a responsive HTML5/CSS3/JavaScript interface and a persistent **Local Demo Mode**.

---

## 1. Problem Statement

Travelers need a unified, reliable, and responsive cloud platform to search real-time inventory across flights, hotels, and multi-day vacation packages, compare tiers and promo discounts, receive instant booking confirmation and status alerts, modify or cancel trips with transparent refund calculation, and allow operators to manage listings and travel advisories at scale.

## 2. Key Features

- **Unified Travel Catalog**: Search, filter, and sort direct flights, boutique hotels/villas, and curated tour packages by keyword, origin, category, max price, and rating.
- **Live Server-Side Pricing & Promo Engine**: Dynamic cabin/room/package tier multipliers, multi-night hotel calculation, taxes/fees, and promo codes (`WELCOME15`, `TRAVEL10`, `SUMMER25`).
- **End-to-End Booking Workflow**: Reserve inventory with automatic seat/room decrement, unique 6-character PNR codes, printable E-Ticket/Receipt view, trip modification with inventory delta reconciliation, and policy-based cancellation refunds.
- **Traveler Accounts & Wishlist**: Salted password hashing (`Werkzeug`), session cookies, saved wishlist trips, personal SNS notification inbox, and verified star reviews that recalculate listing ratings.
- **Admin Cloud Operations Console**: Live KPI metrics, category revenue bar visualization, low-inventory alerts, full CRUD on travel listings, booking status transitions, SNS travel advisory broadcasts, and AWS table/mode inspector.
- **Dual Runtime Modes**:
  - **AWS Mode**: Uses Amazon DynamoDB & Amazon SNS via Boto3's default credential chain (IAM Instance Profile on EC2).
  - **Local Demo Mode**: Works offline out-of-the-box with persistent atomic JSON storage (`instance/demo_data.json`) and simulated SNS logs (`instance/notifications.log`).

## 3. Technology Stack

| Layer | Technology |
| --- | --- |
| Backend | Python 3, Flask (single file: `app.py`), Gunicorn |
| AWS SDK | Boto3 / Botocore (default credential provider chain) |
| Frontend | HTML5, CSS3 (responsive modern ocean/teal theme), Vanilla ES6+ JavaScript |
| Database | Amazon DynamoDB (5 tables) / Local JSON (`instance/demo_data.json`) |
| Notifications | Amazon SNS / Local SNS Simulation Inbox & Log |
| Hosting | Amazon EC2 (Amazon Linux 2023 / Ubuntu 22.04+) + Nginx |
| Security & Auth | AWS IAM Roles & EC2 Instance Profile (least-privilege) |

## 4. Project Structure

```text
travel-go/
├── app.py                  # Complete Flask backend, DynamoDB & SNS integration, REST APIs
├── requirements.txt        # Python dependencies
├── README.md               # Architecture, setup, DynamoDB, IAM, SNS & EC2 deployment docs
├── .gitignore              # Git ignore rules
├── .env.example            # Non-secret environment variable template
├── aws/
│   ├── iam-policy.json     # Least-privilege IAM policy for DynamoDB + SNS
│   └── ec2-setup.sh        # Automated EC2 deployment script (systemd + Gunicorn + Nginx)
├── templates/
│   ├── base.html           # Shared navigation, SNS drawer, toast container & footer
│   ├── index.html          # Hero search widget, destinations, featured deals, AWS strip
│   ├── explore.html        # Filterable flights, hotels & packages catalog
│   ├── listing_detail.html # Showcase, live quote widget, promo codes & reviews
│   ├── bookings.html       # My Trips, modify/cancel modals, E-Ticket & wishlist
│   ├── admin.html          # Admin KPIs, CRUD listings, booking status & SNS advisory
│   └── auth.html           # Sign In / Create Account with quick demo autofill
├── static/
│   ├── css/
│   │   └── style.css       # Complete responsive design system + print styles
│   ├── js/
│   │   └── script.js       # API-driven frontend logic for every page & modal
│   └── images/             # High-resolution local travel photography
└── instance/
    └── demo_data.json      # Auto-seeded persistent store for Local Demo Mode
```

## 5. Application Architecture

```text
[ Browser (HTML5 / CSS3 / JS) ]
            │
            ▼ HTTPS / HTTP
[ Nginx Reverse Proxy (EC2 Port 80) ]
            │
            ▼ WSGI
[ Gunicorn + Flask (app.py) ]  ──(IAM Instance Profile)──►  [ Boto3 Default Chain ]
                                                                │             │
                                                                ▼             ▼
                                                     [ Amazon DynamoDB ]  [ Amazon SNS ]
                                                       (5 Project Tables)  (Event Alerts)
```

> **Security Guarantee**: Zero AWS access keys or secret keys are stored in source code, templates, JavaScript, or `.env` files. On EC2, attach an IAM Instance Profile containing `aws/iam-policy.json`.

## 6. DynamoDB Table Design

| Table Name (Env Var) | Partition Key | Sort Key | Global Secondary Index (GSI) | Purpose |
| --- | --- | --- | --- | --- |
| `TravelGo_Users` (`DDB_USERS_TABLE`) | `user_id` (S) | — | `EmailIndex` (`email` S) | Traveler & admin accounts, membership tiers, wishlist |
| `TravelGo_Listings` (`DDB_LISTINGS_TABLE`) | `listing_id` (S) | — | `CategoryIndex` (`category` S, `price` N) | Flights, hotels, packages, pricing, inventory, ratings |
| `TravelGo_Bookings` (`DDB_BOOKINGS_TABLE`) | `booking_id` (S) | — | `UserBookingsIndex` (`user_id` S, `created_at` S) | Reservations, PNR codes, totals, refunds, statuses |
| `TravelGo_Notifications` (`DDB_NOTIFICATIONS_TABLE`) | `notification_id` (S) | `created_at` (S) | `UserNotificationsIndex` (`user_id` S, `created_at` S) | SNS & simulated alert history |
| `TravelGo_Reviews` (`DDB_REVIEWS_TABLE`) | `listing_id` (S) | `review_id` (S) | — | Traveler ratings & comments |

### AWS CLI Table Creation Commands

```bash
REGION="us-east-1"

aws dynamodb create-table --region $REGION \
  --table-name TravelGo_Users \
  --attribute-definitions AttributeName=user_id,AttributeType=S AttributeName=email,AttributeType=S \
  --key-schema AttributeName=user_id,KeyType=HASH \
  --global-secondary-indexes '[{"IndexName":"EmailIndex","KeySchema":[{"AttributeName":"email","KeyType":"HASH"}],"Projection":{"ProjectionType":"ALL"}}]' \
  --billing-mode PAY_PER_REQUEST

aws dynamodb create-table --region $REGION \
  --table-name TravelGo_Listings \
  --attribute-definitions AttributeName=listing_id,AttributeType=S AttributeName=category,AttributeType=S AttributeName=price,AttributeType=N \
  --key-schema AttributeName=listing_id,KeyType=HASH \
  --global-secondary-indexes '[{"IndexName":"CategoryIndex","KeySchema":[{"AttributeName":"category","KeyType":"HASH"},{"AttributeName":"price","KeyType":"RANGE"}],"Projection":{"ProjectionType":"ALL"}}]' \
  --billing-mode PAY_PER_REQUEST

aws dynamodb create-table --region $REGION \
  --table-name TravelGo_Bookings \
  --attribute-definitions AttributeName=booking_id,AttributeType=S AttributeName=user_id,AttributeType=S AttributeName=created_at,AttributeType=S \
  --key-schema AttributeName=booking_id,KeyType=HASH \
  --global-secondary-indexes '[{"IndexName":"UserBookingsIndex","KeySchema":[{"AttributeName":"user_id","KeyType":"HASH"},{"AttributeName":"created_at","KeyType":"RANGE"}],"Projection":{"ProjectionType":"ALL"}}]' \
  --billing-mode PAY_PER_REQUEST

aws dynamodb create-table --region $REGION \
  --table-name TravelGo_Notifications \
  --attribute-definitions AttributeName=notification_id,AttributeType=S AttributeName=created_at,AttributeType=S AttributeName=user_id,AttributeType=S \
  --key-schema AttributeName=notification_id,KeyType=HASH AttributeName=created_at,KeyType=RANGE \
  --global-secondary-indexes '[{"IndexName":"UserNotificationsIndex","KeySchema":[{"AttributeName":"user_id","KeyType":"HASH"},{"AttributeName":"created_at","KeyType":"RANGE"}],"Projection":{"ProjectionType":"ALL"}}]' \
  --billing-mode PAY_PER_REQUEST

aws dynamodb create-table --region $REGION \
  --table-name TravelGo_Reviews \
  --attribute-definitions AttributeName=listing_id,AttributeType=S AttributeName=review_id,AttributeType=S \
  --key-schema AttributeName=listing_id,KeyType=HASH AttributeName=review_id,KeyType=RANGE \
  --billing-mode PAY_PER_REQUEST
```

## 7. IAM Role & Permission Requirements

1. Create an IAM Policy using [`aws/iam-policy.json`](aws/iam-policy.json) (replace `<ACCOUNT_ID>` and region if not `us-east-1`).
2. Create an IAM Role for **EC2** (trusted service: `ec2.amazonaws.com`) and attach that policy.
3. Attach the resulting IAM Instance Profile to your EC2 instance.
4. No access keys are ever placed on the instance or in code.

## 8. Amazon SNS Topic Configuration

```bash
# 1. Create the SNS topic
aws sns create-topic --name TravelGo-Notifications --region us-east-1

# 2. Subscribe an email address for live booking alerts (confirm via email link)
aws sns subscribe \
  --topic-arn arn:aws:sns:us-east-1:<ACCOUNT_ID>:TravelGo-Notifications \
  --protocol email \
  --notification-endpoint ops@example.com
```

SNS events triggered automatically by Travel Go:
- `WELCOME_USER` — New traveler registration
- `BOOKING_CONFIRMED` — New flight, hotel, or package booking
- `BOOKING_MODIFIED` — Date, tier, or traveler count update
- `BOOKING_CANCELLED` — Cancellation with refund calculation
- `STATUS_UPDATED` — Admin status change (`checked_in`, `completed`, `cancelled`)
- `TRAVEL_ADVISORY` — Admin broadcast alert to all subscribers

## 9. Environment Variable Configuration

Copy `.env.example` to `.env` for local overrides (non-secret values only):

| Variable | Default | Description |
| --- | --- | --- |
| `STORAGE_MODE` | `auto` | `local`, `aws`, or `auto` (falls back gracefully to Local Demo Mode) |
| `AWS_REGION` | `us-east-1` | AWS region for DynamoDB & SNS |
| `FLASK_SECRET_KEY` | ephemeral | Random secret key for signing Flask session cookies |
| `PORT` | `5000` | Server port |
| `DDB_USERS_TABLE` | `TravelGo_Users` | DynamoDB users table name |
| `DDB_LISTINGS_TABLE` | `TravelGo_Listings` | DynamoDB listings table name |
| `DDB_BOOKINGS_TABLE` | `TravelGo_Bookings` | DynamoDB bookings table name |
| `DDB_NOTIFICATIONS_TABLE` | `TravelGo_Notifications` | DynamoDB notifications table name |
| `DDB_REVIEWS_TABLE` | `TravelGo_Reviews` | DynamoDB reviews table name |
| `SNS_TOPIC_ARN` | *(empty)* | Amazon SNS Topic ARN (leave empty for local simulation) |

## 10. Local Installation & Execution

```bash
# Create virtual environment
python -m venv .venv

# Activate (Windows PowerShell)
.venv\Scripts\Activate.ps1
# Activate (macOS / Linux)
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Run Travel Go (starts on http://127.0.0.1:5000 in Local Demo Mode)
python app.py
```

### Demo Accounts (Seeded in Local Demo Mode)
- **Traveler**: `alex@travelgo.demo` / `Travel123!`
- **Admin**: `admin@travelgo.demo` / `Admin123!`

### Promo Codes
- `WELCOME15` — 15% off (min $100, up to $250)
- `TRAVEL10` — 10% off any booking (min $50)
- `SUMMER25` — 25% off hotels & packages (min $300, up to $450)

## 11. Amazon EC2 Deployment Steps

1. Launch an **Amazon Linux 2023** or **Ubuntu 22.04 LTS** EC2 instance (`t3.small` recommended).
2. Security Group inbound rules: allow **TCP 22** (your IP) and **TCP 80** (`0.0.0.0/0`).
3. Attach the **IAM Instance Profile** configured in Section 7.
4. Create the 5 DynamoDB tables (Section 6) and the SNS topic (Section 8).
5. Upload/clone the repository to `/opt/travel-go`.
6. Run the bootstrap script:
   ```bash
   export AWS_REGION=us-east-1
   export SNS_TOPIC_ARN=arn:aws:sns:us-east-1:<ACCOUNT_ID>:TravelGo-Notifications
   chmod +x aws/ec2-setup.sh
   ./aws/ec2-setup.sh
   ```
7. Verify health: `curl http://127.0.0.1/api/health`

## 12. Testing Instructions

```bash
# Verify health endpoint
curl http://127.0.0.1:5000/api/health

# Verify catalog API
curl "http://127.0.0.1:5000/api/listings?category=hotel"
```

End-to-end checks performed in Local Demo Mode include: page loading (HTTP 200), static asset delivery, registration/login/logout, search & filter APIs, server-side quote & promo calculation, booking creation with inventory decrement & PNR generation, trip modification, cancellation refund & inventory restoration, review posting with rating recalculation, SNS notification simulation, admin CRUD & analytics, and persistence across server restarts.
