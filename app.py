"""
Travel Go — Cloud-Based Travel Booking Platform
Single-file Flask backend with Amazon DynamoDB, Amazon SNS, IAM-based Boto3 auth,
and persistent Local Demo Mode fallback.

Security:
  - No AWS access keys or secret keys are hardcoded or requested.
  - Uses Boto3's default credential provider chain (IAM Instance Profile on EC2).
  - Reads only non-secret configuration from environment variables.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import random
import re
import secrets
import string
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from flask import (
    Flask,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

try:
    import boto3
    from boto3.dynamodb.conditions import Attr, Key
    from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

    BOTO3_AVAILABLE = True
except ImportError:
    boto3 = None
    Attr = None
    Key = None
    BotoCoreError = Exception
    ClientError = Exception
    NoCredentialsError = Exception
    BOTO3_AVAILABLE = False

# ---------------------------------------------------------------------------
# Logging & Configuration
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("travel-go")

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
LOCAL_DATA_PATH = INSTANCE_DIR / "demo_data.json"
LOCAL_SNS_LOG_PATH = INSTANCE_DIR / "notifications.log"

# Non-secret environment configuration
REQUESTED_STORAGE_MODE = os.getenv("STORAGE_MODE", "auto").strip().lower()
AWS_REGION = os.getenv("AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "us-east-1")).strip()
SNS_TOPIC_ARN = os.getenv("SNS_TOPIC_ARN", "").strip()
SNS_SENDER_NAME = os.getenv("SNS_SENDER_NAME", "Travel Go Cloud Alerts").strip()

TABLE_CONFIG = {
    "users": os.getenv("DDB_USERS_TABLE", "TravelGo_Users").strip(),
    "listings": os.getenv("DDB_LISTINGS_TABLE", "TravelGo_Listings").strip(),
    "bookings": os.getenv("DDB_BOOKINGS_TABLE", "TravelGo_Bookings").strip(),
    "notifications": os.getenv("DDB_NOTIFICATIONS_TABLE", "TravelGo_Notifications").strip(),
    "reviews": os.getenv("DDB_REVIEWS_TABLE", "TravelGo_Reviews").strip(),
}

app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(BASE_DIR / "static"),
)
app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["JSON_SORT_KEYS"] = False

if not os.getenv("FLASK_SECRET_KEY"):
    logger.warning(
        "FLASK_SECRET_KEY not set — using an ephemeral key for this session. "
        "Set FLASK_SECRET_KEY in production on EC2."
    )

# ---------------------------------------------------------------------------
# Domain Constants
# ---------------------------------------------------------------------------

VALID_CATEGORIES = ("flight", "hotel", "package")
VALID_BOOKING_STATUSES = ("confirmed", "checked_in", "completed", "cancelled")

TIER_MULTIPLIERS: Dict[str, Dict[str, float]] = {
    "flight": {
        "Economy": 1.0,
        "Premium Economy": 1.45,
        "Business": 2.35,
        "First Class": 3.4,
    },
    "hotel": {
        "Standard Room": 1.0,
        "Deluxe Ocean View": 1.35,
        "Executive Suite": 1.85,
        "Presidential Villa": 2.6,
    },
    "package": {
        "Classic": 1.0,
        "Luxury": 1.45,
        "VIP Private": 2.1,
    },
}

PROMO_CODES: Dict[str, Dict[str, Any]] = {
    "WELCOME15": {
        "discount_pct": 0.15,
        "min_subtotal": 100.0,
        "max_discount": 250.0,
        "categories": ["flight", "hotel", "package"],
        "label": "15% off first booking (up to $250)",
    },
    "TRAVEL10": {
        "discount_pct": 0.10,
        "min_subtotal": 50.0,
        "max_discount": 200.0,
        "categories": ["flight", "hotel", "package"],
        "label": "10% off any booking",
    },
    "SUMMER25": {
        "discount_pct": 0.25,
        "min_subtotal": 300.0,
        "max_discount": 450.0,
        "categories": ["hotel", "package"],
        "label": "25% off hotels & packages (min $300)",
    },
}

TAX_FEE_RATE = 0.12

# ---------------------------------------------------------------------------
# Serialization & Validation Helpers
# ---------------------------------------------------------------------------


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _to_ddb(obj: Any) -> Any:
    """Recursively convert floats to Decimal for Amazon DynamoDB compatibility."""
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, float):
        return Decimal(str(round(obj, 4)))
    if isinstance(obj, list):
        return [_to_ddb(i) for i in obj]
    if isinstance(obj, dict):
        return {k: _to_ddb(v) for k, v in obj.items() if v is not None}
    return obj


def _from_ddb(obj: Any) -> Any:
    """Recursively convert DynamoDB Decimal values back to int/float."""
    if isinstance(obj, Decimal):
        if obj % 1 == 0:
            return int(obj)
        return float(obj)
    if isinstance(obj, list):
        return [_from_ddb(i) for i in obj]
    if isinstance(obj, dict):
        return {k: _from_ddb(v) for k, v in obj.items()}
    return obj


def sanitize_user(user: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in user.items() if k != "password_hash"}


def generate_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


def generate_pnr() -> str:
    chars = string.ascii_uppercase + string.digits
    return "".join(random.choices(chars, k=6))


def is_valid_email(email: str) -> bool:
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email or ""))


def parse_iso_date(value: str) -> Optional[date]:
    if not value:
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Seed Data Generator (Travel Go Domain Only)
# ---------------------------------------------------------------------------


def build_seed_data() -> Dict[str, List[Dict[str, Any]]]:
    today = date.today()
    now = utc_now_iso()

    users = [
        {
            "user_id": "USR-ADMIN01",
            "full_name": "Elena Vance",
            "email": "admin@travelgo.demo",
            "phone": "+1-555-0199",
            "password_hash": generate_password_hash("Admin123!"),
            "role": "admin",
            "membership_tier": "Operations Admin",
            "saved_listings": ["PKG-301", "HTL-202"],
            "created_at": now,
        },
        {
            "user_id": "USR-TRAV001",
            "full_name": "Alex Morgan",
            "email": "alex@travelgo.demo",
            "phone": "+1-555-0142",
            "password_hash": generate_password_hash("Travel123!"),
            "role": "traveler",
            "membership_tier": "Gold Explorer",
            "saved_listings": ["HTL-201", "PKG-302"],
            "created_at": now,
        },
    ]

    listings = [
        # ---- FLIGHTS ----
        {
            "listing_id": "FLT-101",
            "category": "flight",
            "title": "New York (JFK) → Tokyo (HND)",
            "provider": "SkyHorizon Airlines",
            "origin": "New York (JFK)",
            "destination": "Tokyo (HND)",
            "country": "Japan",
            "description": (
                "Nonstop transpacific Dreamliner service featuring lie-flat Business suites, "
                "curated Japanese & Western dining, high-speed cabin Wi-Fi, and 2 checked bags."
            ),
            "price": 780.0,
            "original_price": 940.0,
            "currency": "USD",
            "available_units": 28,
            "total_units": 48,
            "rating": 4.8,
            "review_count": 2,
            "image_url": "/static/images/dest-tokyo.jpg",
            "highlights": ["Nonstop 13h 55m", "Boeing 787-9 Dreamliner", "Free cabin Wi-Fi", "2 checked bags"],
            "amenities": ["In-flight Wi-Fi", "Chef Meals", "Seatback 4K", "Priority Boarding"],
            "metadata": {
                "flight_number": "SH-402",
                "departure_time": "11:20 AM",
                "arrival_time": "02:15 PM (+1)",
                "duration": "13h 55m",
                "stops": "Nonstop",
                "aircraft": "Boeing 787-9",
            },
            "is_featured": True,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
        {
            "listing_id": "FLT-102",
            "category": "flight",
            "title": "London (LHR) → Santorini (JTR)",
            "provider": "Aegean Breeze Airways",
            "origin": "London (LHR)",
            "destination": "Santorini (JTR)",
            "country": "Greece",
            "description": (
                "Direct sunlit Mediterranean escape departing Heathrow Terminal 2. Enjoy extra "
                "legroom seating, Aegean snacks, and streamlined island arrival."
            ),
            "price": 245.0,
            "original_price": 320.0,
            "currency": "USD",
            "available_units": 19,
            "total_units": 36,
            "rating": 4.6,
            "review_count": 1,
            "image_url": "/static/images/dest-santorini.jpg",
            "highlights": ["Direct 3h 50m", "Morning Departure", "Carry-on included", "Flexible rebooking"],
            "amenities": ["Extra Legroom", "Greek Refreshments", "USB-C Power", "Mobile Boarding"],
            "metadata": {
                "flight_number": "AB-118",
                "departure_time": "07:45 AM",
                "arrival_time": "01:35 PM",
                "duration": "3h 50m",
                "stops": "Nonstop",
                "aircraft": "Airbus A321neo",
            },
            "is_featured": False,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
        {
            "listing_id": "FLT-103",
            "category": "flight",
            "title": "Singapore (SIN) → Bali (DPS)",
            "provider": "Pacific Crest Air",
            "origin": "Singapore (SIN)",
            "destination": "Bali (DPS)",
            "country": "Indonesia",
            "description": (
                "Frequent daily hop from Changi Terminal 3 straight to Ngurah Rai International. "
                "Seamless connections, generous baggage allowance, and complimentary tropical drinks."
            ),
            "price": 165.0,
            "original_price": 210.0,
            "currency": "USD",
            "available_units": 34,
            "total_units": 42,
            "rating": 4.7,
            "review_count": 0,
            "image_url": "/static/images/dest-bali.jpg",
            "highlights": ["Nonstop 2h 40m", "Multiple daily flights", "Changi fast-track", "Complimentary drinks"],
            "amenities": ["Wi-Fi Messaging", "Hot Meal", "Seat Selection", "25kg Baggage"],
            "metadata": {
                "flight_number": "PC-725",
                "departure_time": "09:10 AM",
                "arrival_time": "11:50 AM",
                "duration": "2h 40m",
                "stops": "Nonstop",
                "aircraft": "Airbus A320neo",
            },
            "is_featured": False,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
        {
            "listing_id": "FLT-104",
            "category": "flight",
            "title": "Dubai (DXB) → Zurich (ZRH)",
            "provider": "AlpineJet International",
            "origin": "Dubai (DXB)",
            "destination": "Zurich (ZRH)",
            "country": "Switzerland",
            "description": (
                "Direct daytime flight connecting Dubai with the heart of the Swiss Alps. "
                "Complimentary Swiss rail transfer discount voucher included with Business & First."
            ),
            "price": 540.0,
            "original_price": 660.0,
            "currency": "USD",
            "available_units": 14,
            "total_units": 30,
            "rating": 4.9,
            "review_count": 0,
            "image_url": "/static/images/dest-swiss.jpg",
            "highlights": ["Nonstop 6h 25m", "Chocolatier Welcome", "Swiss Rail Perk", "30kg Baggage"],
            "amenities": ["Lounge Option", "Wi-Fi", "Alpine Dining", "Noise-Cancelling Audio"],
            "metadata": {
                "flight_number": "AJ-88",
                "departure_time": "08:30 AM",
                "arrival_time": "01:55 PM",
                "duration": "6h 25m",
                "stops": "Nonstop",
                "aircraft": "Airbus A350-900",
            },
            "is_featured": True,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
        # ---- HOTELS ----
        {
            "listing_id": "HTL-201",
            "category": "hotel",
            "title": "Caldera Horizon Cliffside Suites",
            "provider": "Horizon Boutique Collection",
            "origin": "Oia Village",
            "destination": "Santorini",
            "country": "Greece",
            "description": (
                "Carved into Oia's volcanic cliffs with unobstructed sunset views over the Aegean. "
                "Each suite features a heated infinity plunge pool, private terrace breakfast, and concierge service."
            ),
            "price": 320.0,
            "original_price": 410.0,
            "currency": "USD",
            "available_units": 9,
            "total_units": 16,
            "rating": 4.9,
            "review_count": 1,
            "image_url": "/static/images/dest-santorini.jpg",
            "highlights": ["Private Plunge Pool", "Sunset Caldera Views", "Daily Breakfast", "Airport Transfer"],
            "amenities": ["Infinity Pool", "Free Wi-Fi", "Spa & Massage", "Terrace Dining", "24h Concierge"],
            "metadata": {
                "star_rating": 5,
                "room_type": "Caldera Suite",
                "check_in": "03:00 PM",
                "check_out": "11:00 AM",
                "property_type": "Luxury Boutique Resort",
            },
            "is_featured": True,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
        {
            "listing_id": "HTL-202",
            "category": "hotel",
            "title": "Shinjuku Sky Palace Hotel",
            "provider": "Koto Hospitality Group",
            "origin": "Shinjuku Ward",
            "destination": "Tokyo",
            "country": "Japan",
            "description": (
                "Towering 42 stories above Tokyo's neon pulse with floor-to-ceiling Mount Fuji views, "
                "a tranquil rooftop onsen bathhouse, and direct indoor access to Shinjuku Station."
            ),
            "price": 215.0,
            "original_price": 270.0,
            "currency": "USD",
            "available_units": 22,
            "total_units": 40,
            "rating": 4.7,
            "review_count": 0,
            "image_url": "/static/images/dest-tokyo.jpg",
            "highlights": ["Rooftop Onsen Spa", "Mount Fuji Views", "Station Direct Access", "Skyline Cocktail Bar"],
            "amenities": ["Onsen Bath", "Fitness Center", "High-Speed Wi-Fi", "Ramen Lounge", "Luggage Storage"],
            "metadata": {
                "star_rating": 4,
                "room_type": "Horizon King",
                "check_in": "03:00 PM",
                "check_out": "12:00 PM",
                "property_type": "City Skyscraper Hotel",
            },
            "is_featured": False,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
        {
            "listing_id": "HTL-203",
            "category": "hotel",
            "title": "Ubud Emerald Canopy Villas",
            "provider": "Serenity Island Retreats",
            "origin": "Ubud Highlands",
            "destination": "Bali",
            "country": "Indonesia",
            "description": (
                "Private bamboo and teak villas floating above emerald rice terraces. Wake up to "
                "misty jungle sunrises, complimentary morning yoga, and organic Balinese spa rituals."
            ),
            "price": 185.0,
            "original_price": 250.0,
            "currency": "USD",
            "available_units": 11,
            "total_units": 18,
            "rating": 4.9,
            "review_count": 1,
            "image_url": "/static/images/dest-bali.jpg",
            "highlights": ["Terrace Infinity Pool", "Daily Yoga Classes", "Floating Breakfast", "Eco-Luxury Design"],
            "amenities": ["Private Pool", "Ayurvedic Spa", "Yoga Pavilion", "Free Wi-Fi", "Scooter Rental"],
            "metadata": {
                "star_rating": 5,
                "room_type": "Canopy Pool Villa",
                "check_in": "02:00 PM",
                "check_out": "12:00 PM",
                "property_type": "Rainforest Sanctuary",
            },
            "is_featured": True,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
        {
            "listing_id": "HTL-204",
            "category": "hotel",
            "title": "Azure Lagoon Overwater Retreat",
            "provider": "Coral Crest Resorts",
            "origin": "Baa Atoll",
            "destination": "Maldives",
            "country": "Maldives",
            "description": (
                "Step directly from your private teak deck into crystal-clear turquoise reef waters. "
                "Includes glass-floor viewing lounge, snorkel gear, and sunset dolphin cruise."
            ),
            "price": 460.0,
            "original_price": 590.0,
            "currency": "USD",
            "available_units": 6,
            "total_units": 12,
            "rating": 5.0,
            "review_count": 0,
            "image_url": "/static/images/dest-maldives.jpg",
            "highlights": ["Direct Reef Access", "Glass Floor Lounge", "Seaplane Lounge", "Sunset Cruise"],
            "amenities": ["Overwater Deck", "All-Day Dining", "Dive Center", "Free Wi-Fi", "Butler Service"],
            "metadata": {
                "star_rating": 5,
                "room_type": "Lagoon Overwater Villa",
                "check_in": "02:00 PM",
                "check_out": "12:00 PM",
                "property_type": "Private Island Resort",
            },
            "is_featured": True,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
        # ---- PACKAGES ----
        {
            "listing_id": "PKG-301",
            "category": "package",
            "title": "Swiss Alps Glacier Express Escape",
            "provider": "Travel Go Signature Tours",
            "origin": "Zurich",
            "destination": "Zermatt & St. Moritz",
            "country": "Switzerland",
            "description": (
                "7-day curated alpine journey combining panoramic Glacier Express first-class rail, "
                "chalet stays in Zermatt, guided lake hikes, and Swiss fondue tasting evenings."
            ),
            "price": 1490.0,
            "original_price": 1820.0,
            "currency": "USD",
            "available_units": 12,
            "total_units": 20,
            "rating": 4.9,
            "review_count": 1,
            "image_url": "/static/images/dest-swiss.jpg",
            "highlights": ["7 Days / 6 Nights", "Glacier Express Rail", "4-Star Chalets", "Daily Breakfast & Tour"],
            "amenities": ["Scenic Rail Pass", "Boutique Hotels", "Local Guide", "Cable Car Tickets", "Transfers"],
            "metadata": {
                "duration_days": 7,
                "duration_label": "7 Days / 6 Nights",
                "group_size": "Max 14 travelers",
                "inclusions": "Rail Pass, 6 Nights Stay, Breakfast, Guided Hikes",
            },
            "is_featured": True,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
        {
            "listing_id": "PKG-302",
            "category": "package",
            "title": "Maldives Overwater Paradise Week",
            "provider": "Travel Go Signature Tours",
            "origin": "Male Airport",
            "destination": "Baa Atoll, Maldives",
            "country": "Maldives",
            "description": (
                "All-inclusive 6-day island sanctuary featuring roundtrip seaplane transfers, "
                "overwater bungalow accommodation, snorkeling safaris, and candlelit beach dining."
            ),
            "price": 2150.0,
            "original_price": 2590.0,
            "currency": "USD",
            "available_units": 8,
            "total_units": 14,
            "rating": 5.0,
            "review_count": 0,
            "image_url": "/static/images/dest-maldives.jpg",
            "highlights": ["6 Days / 5 Nights", "Seaplane Transfers", "All-Inclusive Dining", "Reef Safari"],
            "amenities": ["Overwater Villa", "All Meals & Drinks", "Snorkeling Tour", "Spa Credit", "Speedboat"],
            "metadata": {
                "duration_days": 6,
                "duration_label": "6 Days / 5 Nights",
                "group_size": "Private / Couples",
                "inclusions": "Villa, Seaplane, All Meals, Reef Excursion",
            },
            "is_featured": True,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
        {
            "listing_id": "PKG-303",
            "category": "package",
            "title": "Bali Wellness & Island Hopping",
            "provider": "Travel Go Signature Tours",
            "origin": "Denpasar (DPS)",
            "destination": "Ubud & Nusa Penida",
            "country": "Indonesia",
            "description": (
                "Immerse yourself in 5 restorative days across Ubud's jungle villas, sacred water temples, "
                "private Balinese cooking classes, and a fast-boat cliff excursion to Nusa Penida."
            ),
            "price": 890.0,
            "original_price": 1120.0,
            "currency": "USD",
            "available_units": 16,
            "total_units": 24,
            "rating": 4.8,
            "review_count": 0,
            "image_url": "/static/images/dest-bali.jpg",
            "highlights": ["5 Days / 4 Nights", "Villa + Spa Ritual", "Nusa Penida Boat", "Cooking Class"],
            "amenities": ["Private Driver", "Jungle Villa", "Spa Session", "Boat Transfers", "Breakfast Daily"],
            "metadata": {
                "duration_days": 5,
                "duration_label": "5 Days / 4 Nights",
                "group_size": "Max 10 travelers",
                "inclusions": "Villas, Private Tours, Spa, Fast Boat, Meals",
            },
            "is_featured": False,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
        {
            "listing_id": "PKG-304",
            "category": "package",
            "title": "Tokyo & Kyoto Heritage Discovery",
            "provider": "Travel Go Signature Tours",
            "origin": "Tokyo (HND)",
            "destination": "Tokyo, Hakone & Kyoto",
            "country": "Japan",
            "description": (
                "8-day cultural journey linking Tokyo's futuristic skyline with Shinkansen bullet trains, "
                "Hakone hot springs under Mount Fuji, and Kyoto's bamboo groves and tea houses."
            ),
            "price": 1680.0,
            "original_price": 1990.0,
            "currency": "USD",
            "available_units": 10,
            "total_units": 18,
            "rating": 4.9,
            "review_count": 0,
            "image_url": "/static/images/dest-tokyo.jpg",
            "highlights": ["8 Days / 7 Nights", "Bullet Train Pass", "Kyoto Tea Ceremony", "Hakone Ryokan Stay"],
            "amenities": ["JR Pass", "4-Star Hotels", "English Guide", "Tea Ceremony", "Breakfast"],
            "metadata": {
                "duration_days": 8,
                "duration_label": "8 Days / 7 Nights",
                "group_size": "Max 12 travelers",
                "inclusions": "Hotels, Shinkansen, Guided Walks, Tea Ritual",
            },
            "is_featured": False,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
    ]

    bookings = [
        {
            "booking_id": "TG-901204",
            "user_id": "USR-TRAV001",
            "user_name": "Alex Morgan",
            "user_email": "alex@travelgo.demo",
            "user_phone": "+1-555-0142",
            "listing_id": "FLT-101",
            "category": "flight",
            "listing_title": "New York (JFK) → Tokyo (HND)",
            "provider": "SkyHorizon Airlines",
            "origin": "New York (JFK)",
            "destination": "Tokyo (HND)",
            "image_url": "/static/images/dest-tokyo.jpg",
            "start_date": (today + timedelta(days=18)).isoformat(),
            "end_date": (today + timedelta(days=26)).isoformat(),
            "quantity": 2,
            "tier_option": "Economy",
            "special_requests": "Window seats together, vegetarian meal option.",
            "promo_code": "TRAVEL10",
            "base_amount": 1560.0,
            "discount_amount": 156.0,
            "taxes_fees": 168.48,
            "total_amount": 1572.48,
            "payment_method": "Visa •••• 4242",
            "payment_status": "paid",
            "booking_status": "confirmed",
            "pnr_code": "SH9X4K",
            "created_at": now,
            "updated_at": now,
        },
        {
            "booking_id": "TG-901189",
            "user_id": "USR-TRAV001",
            "user_name": "Alex Morgan",
            "user_email": "alex@travelgo.demo",
            "user_phone": "+1-555-0142",
            "listing_id": "HTL-201",
            "category": "hotel",
            "listing_title": "Caldera Horizon Cliffside Suites",
            "provider": "Horizon Boutique Collection",
            "origin": "Oia Village",
            "destination": "Santorini",
            "image_url": "/static/images/dest-santorini.jpg",
            "start_date": (today + timedelta(days=2)).isoformat(),
            "end_date": (today + timedelta(days=5)).isoformat(),
            "quantity": 1,
            "tier_option": "Deluxe Ocean View",
            "special_requests": "Late sunset check-in around 6 PM.",
            "promo_code": "",
            "base_amount": 1296.0,
            "discount_amount": 0.0,
            "taxes_fees": 155.52,
            "total_amount": 1451.52,
            "payment_method": "Mastercard •••• 8810",
            "payment_status": "paid",
            "booking_status": "checked_in",
            "pnr_code": "HB4M2T",
            "created_at": now,
            "updated_at": now,
        },
        {
            "booking_id": "TG-901055",
            "user_id": "USR-TRAV001",
            "user_name": "Alex Morgan",
            "user_email": "alex@travelgo.demo",
            "user_phone": "+1-555-0142",
            "listing_id": "PKG-301",
            "category": "package",
            "listing_title": "Swiss Alps Glacier Express Escape",
            "provider": "Travel Go Signature Tours",
            "origin": "Zurich",
            "destination": "Zermatt & St. Moritz",
            "image_url": "/static/images/dest-swiss.jpg",
            "start_date": (today - timedelta(days=34)).isoformat(),
            "end_date": (today - timedelta(days=27)).isoformat(),
            "quantity": 1,
            "tier_option": "Classic",
            "special_requests": "Front panoramic window seat on Glacier Express.",
            "promo_code": "WELCOME15",
            "base_amount": 1490.0,
            "discount_amount": 223.5,
            "taxes_fees": 151.98,
            "total_amount": 1418.48,
            "payment_method": "Visa •••• 4242",
            "payment_status": "paid",
            "booking_status": "completed",
            "pnr_code": "SA7R9Q",
            "created_at": now,
            "updated_at": now,
        },
    ]

    reviews = [
        {
            "listing_id": "FLT-101",
            "review_id": "REV-1001",
            "user_id": "USR-TRAV001",
            "user_name": "Alex Morgan",
            "rating": 5,
            "title": "Smooth nonstop transpacific flight",
            "comment": "Cabin was spotless, Wi-Fi held up the entire crossing, and the Japanese meal tray was restaurant quality.",
            "travel_date": (today - timedelta(days=40)).isoformat(),
            "created_at": now,
        },
        {
            "listing_id": "FLT-101",
            "review_id": "REV-1002",
            "user_id": "USR-GUEST2",
            "user_name": "Priya Nair",
            "rating": 5,
            "title": "On-time arrival into Haneda",
            "comment": "Loved the spacious Dreamliner windows and super friendly crew throughout the 14-hour flight.",
            "travel_date": (today - timedelta(days=22)).isoformat(),
            "created_at": now,
        },
        {
            "listing_id": "FLT-102",
            "review_id": "REV-1003",
            "user_id": "USR-GUEST3",
            "user_name": "Liam Bennett",
            "rating": 5,
            "title": "Fast boarding and great views",
            "comment": "Arrived in Santorini right after lunch and the approach over the caldera was unforgettable.",
            "travel_date": (today - timedelta(days=15)).isoformat(),
            "created_at": now,
        },
        {
            "listing_id": "HTL-201",
            "review_id": "REV-2001",
            "user_id": "USR-TRAV001",
            "user_name": "Alex Morgan",
            "rating": 5,
            "title": "Best sunset view in Oia",
            "comment": "Waking up to floating breakfast overlooking the Aegean felt like a dream. Concierge arranged everything seamlessly.",
            "travel_date": (today - timedelta(days=18)).isoformat(),
            "created_at": now,
        },
        {
            "listing_id": "HTL-203",
            "review_id": "REV-2002",
            "user_id": "USR-GUEST4",
            "user_name": "Sofia Chen",
            "rating": 5,
            "title": "Pure tranquility in Ubud",
            "comment": "Private plunge pool framed by palm trees and gentle morning mist. Easily the highlight of our Bali trip.",
            "travel_date": (today - timedelta(days=12)).isoformat(),
            "created_at": now,
        },
        {
            "listing_id": "PKG-301",
            "review_id": "REV-3001",
            "user_id": "USR-TRAV001",
            "user_name": "Alex Morgan",
            "rating": 5,
            "title": "Unforgettable alpine rail adventure",
            "comment": "Every transfer between Zurich, Zermatt, and St. Moritz ran like clockwork. Worth every penny!",
            "travel_date": (today - timedelta(days=27)).isoformat(),
            "created_at": now,
        },
    ]

    notifications = [
        {
            "notification_id": "NTF-1001",
            "user_id": "USR-TRAV001",
            "booking_id": "TG-901204",
            "event_type": "BOOKING_CONFIRMED",
            "subject": "Flight Confirmed: JFK → HND (PNR: SH9X4K)",
            "message": "Your booking TG-901204 for 2 passengers on SkyHorizon Airlines is confirmed. Total paid: $1,572.48.",
            "recipient": "alex@travelgo.demo",
            "channel": "LOCAL_SIMULATED",
            "sns_message_id": "sim-sns-seed-1001",
            "delivery_status": "DELIVERED (Simulated)",
            "is_read": False,
            "created_at": now,
        },
        {
            "notification_id": "NTF-1002",
            "user_id": "USR-TRAV001",
            "booking_id": "TG-901189",
            "event_type": "STATUS_UPDATED",
            "subject": "Checked In: Caldera Horizon Cliffside Suites",
            "message": "Welcome to Santorini! Your suite reservation TG-901189 is now checked in. Enjoy the sunset terrace.",
            "recipient": "alex@travelgo.demo",
            "channel": "LOCAL_SIMULATED",
            "sns_message_id": "sim-sns-seed-1002",
            "delivery_status": "DELIVERED (Simulated)",
            "is_read": False,
            "created_at": now,
        },
        {
            "notification_id": "NTF-1003",
            "user_id": "ALL",
            "booking_id": "",
            "event_type": "TRAVEL_ADVISORY",
            "subject": "Summer Travel Deal: Save 25% with SUMMER25",
            "message": "Apply promo code SUMMER25 on hotels and curated vacation packages over $300 to save up to $450!",
            "recipient": "all-subscribers@travelgo-sns",
            "channel": "LOCAL_SIMULATED",
            "sns_message_id": "sim-sns-seed-1003",
            "delivery_status": "DELIVERED (Simulated)",
            "is_read": True,
            "created_at": now,
        },
    ]

    return {
        "users": users,
        "listings": listings,
        "bookings": bookings,
        "reviews": reviews,
        "notifications": notifications,
    }


# ---------------------------------------------------------------------------
# Persistence Layer: Amazon DynamoDB OR Local Persistent JSON
# ---------------------------------------------------------------------------


class TravelGoStore:
    """Unified repository supporting Amazon DynamoDB (AWS Mode) & persistent JSON (Local Demo Mode)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.mode = "local"
        self.aws_error: Optional[str] = None
        self.ddb_resource = None
        self.tables: Dict[str, Any] = {}
        self.sns_client = None
        self._init_backend()

    def _init_backend(self) -> None:
        if REQUESTED_STORAGE_MODE in ("aws", "auto") and BOTO3_AVAILABLE:
            try:
                ddb = boto3.resource("dynamodb", region_name=AWS_REGION)
                client = ddb.meta.client
                # Probe table reachability via IAM role / default credential chain
                client.describe_table(TableName=TABLE_CONFIG["listings"])
                self.ddb_resource = ddb
                self.tables = {k: ddb.Table(v) for k, v in TABLE_CONFIG.items()}
                self.sns_client = boto3.client("sns", region_name=AWS_REGION)
                self.mode = "aws"
                self.aws_error = None
                logger.info("Connected to Amazon DynamoDB (%s) via IAM/default credential chain.", AWS_REGION)
                return
            except (NoCredentialsError, ClientError, BotoCoreError, Exception) as exc:
                self.aws_error = f"{type(exc).__name__}: {exc}"
                if REQUESTED_STORAGE_MODE == "aws":
                    logger.error(
                        "STORAGE_MODE=aws requested, but DynamoDB is unreachable (%s). "
                        "Falling back to Local Demo Mode to keep the app available.",
                        self.aws_error,
                    )
                else:
                    logger.info("AWS not active (%s). Running in Local Demo Mode.", type(exc).__name__)
        elif REQUESTED_STORAGE_MODE == "aws" and not BOTO3_AVAILABLE:
            self.aws_error = "boto3 is not installed."
            logger.error("boto3 not available; falling back to Local Demo Mode.")

        self.mode = "local"
        self._ensure_local_data()

    def _ensure_local_data(self) -> None:
        with self._lock:
            if not LOCAL_DATA_PATH.exists():
                self._save_local(build_seed_data())
                logger.info("Seeded Local Demo Mode store at %s", LOCAL_DATA_PATH)
            else:
                # Validate JSON integrity & ensure all collections exist
                try:
                    data = self._load_local()
                    changed = False
                    seed = None
                    for key in ("users", "listings", "bookings", "reviews", "notifications"):
                        if key not in data or not isinstance(data[key], list):
                            seed = seed or build_seed_data()
                            data[key] = seed[key]
                            changed = True
                    if changed:
                        self._save_local(data)
                except Exception as exc:
                    logger.warning("Corrupt demo_data.json (%s); rebuilding seed file.", exc)
                    self._save_local(build_seed_data())

    def _load_local(self) -> Dict[str, List[Dict[str, Any]]]:
        with LOCAL_DATA_PATH.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    def _save_local(self, data: Dict[str, List[Dict[str, Any]]]) -> None:
        tmp_path = LOCAL_DATA_PATH.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp_path, LOCAL_DATA_PATH)

    def _aws_scan_all(self, table_key: str) -> List[Dict[str, Any]]:
        table = self.tables[table_key]
        items: List[Dict[str, Any]] = []
        resp = table.scan()
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
            items.extend(resp.get("Items", []))
        return [_from_ddb(i) for i in items]

    # ---------- USERS ----------

    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        if self.mode == "aws":
            try:
                resp = self.tables["users"].get_item(Key={"user_id": user_id})
                item = resp.get("Item")
                return _from_ddb(item) if item else None
            except (ClientError, BotoCoreError) as exc:
                logger.error("DynamoDB get_user_by_id error: %s", exc)
                raise
        with self._lock:
            data = self._load_local()
            for u in data["users"]:
                if u["user_id"] == user_id:
                    return copy.deepcopy(u)
            return None

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        norm = email.strip().lower()
        if self.mode == "aws":
            try:
                resp = self.tables["users"].query(
                    IndexName="EmailIndex",
                    KeyConditionExpression=Key("email").eq(norm),
                )
                items = resp.get("Items", [])
                return _from_ddb(items[0]) if items else None
            except ClientError:
                # Fallback scan if GSI wasn't created yet
                for u in self._aws_scan_all("users"):
                    if u.get("email", "").lower() == norm:
                        return u
                return None
        with self._lock:
            data = self._load_local()
            for u in data["users"]:
                if u["email"].strip().lower() == norm:
                    return copy.deepcopy(u)
            return None

    def put_user(self, user: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode == "aws":
            self.tables["users"].put_item(Item=_to_ddb(user))
            return user
        with self._lock:
            data = self._load_local()
            data["users"] = [u for u in data["users"] if u["user_id"] != user["user_id"]]
            data["users"].append(copy.deepcopy(user))
            self._save_local(data)
            return copy.deepcopy(user)

    def count_users(self) -> int:
        if self.mode == "aws":
            return len(self._aws_scan_all("users"))
        with self._lock:
            return len(self._load_local()["users"])

    # ---------- LISTINGS ----------

    def list_listings(self) -> List[Dict[str, Any]]:
        if self.mode == "aws":
            return self._aws_scan_all("listings")
        with self._lock:
            return copy.deepcopy(self._load_local()["listings"])

    def get_listing(self, listing_id: str) -> Optional[Dict[str, Any]]:
        if self.mode == "aws":
            resp = self.tables["listings"].get_item(Key={"listing_id": listing_id})
            item = resp.get("Item")
            return _from_ddb(item) if item else None
        with self._lock:
            for item in self._load_local()["listings"]:
                if item["listing_id"] == listing_id:
                    return copy.deepcopy(item)
            return None

    def put_listing(self, listing: Dict[str, Any]) -> Dict[str, Any]:
        listing["updated_at"] = utc_now_iso()
        if listing.get("available_units", 0) <= 0 and listing.get("status") == "active":
            listing["status"] = "sold_out"
        elif listing.get("available_units", 0) > 0 and listing.get("status") == "sold_out":
            listing["status"] = "active"

        if self.mode == "aws":
            self.tables["listings"].put_item(Item=_to_ddb(listing))
            return listing
        with self._lock:
            data = self._load_local()
            idx = next(
                (i for i, x in enumerate(data["listings"]) if x["listing_id"] == listing["listing_id"]),
                None,
            )
            if idx is None:
                data["listings"].append(copy.deepcopy(listing))
            else:
                data["listings"][idx] = copy.deepcopy(listing)
            self._save_local(data)
            return copy.deepcopy(listing)

    def adjust_listing_units(self, listing_id: str, delta: int) -> Optional[Dict[str, Any]]:
        """Atomically adjust available_units by delta (negative reserves, positive releases)."""
        if self.mode == "aws":
            table = self.tables["listings"]
            if delta < 0:
                needed = abs(delta)
                resp = table.update_item(
                    Key={"listing_id": listing_id},
                    UpdateExpression="SET available_units = available_units - :n, updated_at = :ts",
                    ConditionExpression="available_units >= :n",
                    ExpressionAttributeValues={":n": needed, ":ts": utc_now_iso()},
                    ReturnValues="ALL_NEW",
                )
            else:
                resp = table.update_item(
                    Key={"listing_id": listing_id},
                    UpdateExpression="SET available_units = available_units + :n, #st = :active, updated_at = :ts",
                    ExpressionAttributeNames={"#st": "status"},
                    ExpressionAttributeValues={":n": delta, ":active": "active", ":ts": utc_now_iso()},
                    ReturnValues="ALL_NEW",
                )
            return _from_ddb(resp.get("Attributes"))
        with self._lock:
            data = self._load_local()
            for item in data["listings"]:
                if item["listing_id"] == listing_id:
                    new_units = int(item["available_units"]) + delta
                    if new_units < 0:
                        return None
                    item["available_units"] = new_units
                    item["updated_at"] = utc_now_iso()
                    if new_units == 0 and item.get("status") == "active":
                        item["status"] = "sold_out"
                    elif new_units > 0 and item.get("status") == "sold_out":
                        item["status"] = "active"
                    self._save_local(data)
                    return copy.deepcopy(item)
            return None

    def delete_listing(self, listing_id: str) -> bool:
        if self.mode == "aws":
            self.tables["listings"].delete_item(Key={"listing_id": listing_id})
            return True
        with self._lock:
            data = self._load_local()
            before = len(data["listings"])
            data["listings"] = [x for x in data["listings"] if x["listing_id"] != listing_id]
            if len(data["listings"]) == before:
                return False
            self._save_local(data)
            return True

    # ---------- BOOKINGS ----------

    def list_bookings(self, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if self.mode == "aws":
            if user_id:
                try:
                    resp = self.tables["bookings"].query(
                        IndexName="UserBookingsIndex",
                        KeyConditionExpression=Key("user_id").eq(user_id),
                        ScanIndexForward=False,
                    )
                    return [_from_ddb(i) for i in resp.get("Items", [])]
                except ClientError:
                    items = [b for b in self._aws_scan_all("bookings") if b.get("user_id") == user_id]
                    return sorted(items, key=lambda x: x.get("created_at", ""), reverse=True)
            items = self._aws_scan_all("bookings")
            return sorted(items, key=lambda x: x.get("created_at", ""), reverse=True)
        with self._lock:
            items = self._load_local()["bookings"]
            if user_id:
                items = [b for b in items if b["user_id"] == user_id]
            return copy.deepcopy(sorted(items, key=lambda x: x.get("created_at", ""), reverse=True))

    def get_booking(self, booking_id: str) -> Optional[Dict[str, Any]]:
        if self.mode == "aws":
            resp = self.tables["bookings"].get_item(Key={"booking_id": booking_id})
            item = resp.get("Item")
            return _from_ddb(item) if item else None
        with self._lock:
            for b in self._load_local()["bookings"]:
                if b["booking_id"] == booking_id:
                    return copy.deepcopy(b)
            return None

    def put_booking(self, booking: Dict[str, Any]) -> Dict[str, Any]:
        booking["updated_at"] = utc_now_iso()
        if self.mode == "aws":
            self.tables["bookings"].put_item(Item=_to_ddb(booking))
            return booking
        with self._lock:
            data = self._load_local()
            idx = next(
                (i for i, x in enumerate(data["bookings"]) if x["booking_id"] == booking["booking_id"]),
                None,
            )
            if idx is None:
                data["bookings"].append(copy.deepcopy(booking))
            else:
                data["bookings"][idx] = copy.deepcopy(booking)
            self._save_local(data)
            return copy.deepcopy(booking)

    # ---------- REVIEWS ----------

    def list_reviews(self, listing_id: str) -> List[Dict[str, Any]]:
        if self.mode == "aws":
            resp = self.tables["reviews"].query(
                KeyConditionExpression=Key("listing_id").eq(listing_id)
            )
            items = [_from_ddb(i) for i in resp.get("Items", [])]
            return sorted(items, key=lambda x: x.get("created_at", ""), reverse=True)
        with self._lock:
            items = [r for r in self._load_local()["reviews"] if r["listing_id"] == listing_id]
            return copy.deepcopy(sorted(items, key=lambda x: x.get("created_at", ""), reverse=True))

    def put_review(self, review: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode == "aws":
            self.tables["reviews"].put_item(Item=_to_ddb(review))
            return review
        with self._lock:
            data = self._load_local()
            data["reviews"].append(copy.deepcopy(review))
            self._save_local(data)
            return copy.deepcopy(review)

    # ---------- NOTIFICATIONS ----------

    def list_notifications(self, user_id: Optional[str] = None, is_admin: bool = False) -> List[Dict[str, Any]]:
        if self.mode == "aws":
            items = self._aws_scan_all("notifications")
        else:
            with self._lock:
                items = copy.deepcopy(self._load_local()["notifications"])
        if not is_admin and user_id:
            items = [n for n in items if n.get("user_id") in (user_id, "ALL")]
        return sorted(items, key=lambda x: x.get("created_at", ""), reverse=True)

    def put_notification(self, notification: Dict[str, Any]) -> Dict[str, Any]:
        if self.mode == "aws":
            self.tables["notifications"].put_item(Item=_to_ddb(notification))
            return notification
        with self._lock:
            data = self._load_local()
            data["notifications"].append(copy.deepcopy(notification))
            self._save_local(data)
            return copy.deepcopy(notification)

    def mark_notification_read(self, notification_id: str, user_id: str, is_admin: bool = False) -> bool:
        if self.mode == "aws":
            items = self._aws_scan_all("notifications")
            target = next((n for n in items if n["notification_id"] == notification_id), None)
            if not target:
                return False
            if not is_admin and target.get("user_id") not in (user_id, "ALL"):
                return False
            target["is_read"] = True
            self.tables["notifications"].put_item(Item=_to_ddb(target))
            return True
        with self._lock:
            data = self._load_local()
            for n in data["notifications"]:
                if n["notification_id"] == notification_id:
                    if not is_admin and n.get("user_id") not in (user_id, "ALL"):
                        return False
                    n["is_read"] = True
                    self._save_local(data)
                    return True
            return False

    def mark_all_notifications_read(self, user_id: str, is_admin: bool = False) -> int:
        count = 0
        if self.mode == "aws":
            items = self._aws_scan_all("notifications")
            for n in items:
                if (is_admin or n.get("user_id") in (user_id, "ALL")) and not n.get("is_read"):
                    n["is_read"] = True
                    self.tables["notifications"].put_item(Item=_to_ddb(n))
                    count += 1
            return count
        with self._lock:
            data = self._load_local()
            for n in data["notifications"]:
                if (is_admin or n.get("user_id") in (user_id, "ALL")) and not n.get("is_read"):
                    n["is_read"] = True
                    count += 1
            if count:
                self._save_local(data)
            return count


store = TravelGoStore()

# ---------------------------------------------------------------------------
# Notification Engine (Amazon SNS + Local Simulation Fallback)
# ---------------------------------------------------------------------------


def dispatch_notification(
    *,
    user_id: str,
    event_type: str,
    subject: str,
    message: str,
    recipient: str,
    booking_id: str = "",
) -> Dict[str, Any]:
    """Publish a travel event to Amazon SNS (AWS mode) or simulate locally."""
    notif_id = generate_id("NTF")
    channel = "LOCAL_SIMULATED"
    sns_message_id = f"sim-sns-{uuid.uuid4().hex[:12]}"
    delivery_status = "DELIVERED (Simulated)"

    if store.mode == "aws" and store.sns_client and SNS_TOPIC_ARN:
        try:
            resp = store.sns_client.publish(
                TopicArn=SNS_TOPIC_ARN,
                Subject=f"[{SNS_SENDER_NAME}] {subject}"[:100],
                Message=f"{message}\n\nEvent: {event_type}\nRecipient: {recipient}\nRef: {booking_id or 'N/A'}",
                MessageAttributes={
                    "event_type": {"DataType": "String", "StringValue": event_type},
                    "platform": {"DataType": "String", "StringValue": "TravelGo"},
                },
            )
            channel = "SNS"
            sns_message_id = resp.get("MessageId", sns_message_id)
            delivery_status = "PUBLISHED (Amazon SNS)"
            logger.info("SNS published [%s] MessageId=%s", event_type, sns_message_id)
        except (ClientError, BotoCoreError) as exc:
            delivery_status = f"SNS_FALLBACK ({type(exc).__name__})"
            logger.error("SNS publish failed (%s); recorded locally.", exc)
    else:
        log_entry = {
            "timestamp": utc_now_iso(),
            "event_type": event_type,
            "subject": subject,
            "recipient": recipient,
            "booking_id": booking_id,
            "sns_message_id": sns_message_id,
            "message": message,
        }
        try:
            with LOCAL_SNS_LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(log_entry, ensure_ascii=False) + "\n")
        except OSError:
            pass
        logger.info("[SNS SIMULATED] %s | To: %s | %s", event_type, recipient, subject)

    record = {
        "notification_id": notif_id,
        "user_id": user_id,
        "booking_id": booking_id,
        "event_type": event_type,
        "subject": subject,
        "message": message,
        "recipient": recipient,
        "channel": channel,
        "sns_message_id": sns_message_id,
        "delivery_status": delivery_status,
        "is_read": False,
        "created_at": utc_now_iso(),
    }
    return store.put_notification(record)


# ---------------------------------------------------------------------------
# Pricing & Refund Helpers
# ---------------------------------------------------------------------------


def calculate_quote(
    listing: Dict[str, Any],
    quantity: int,
    tier_option: str,
    start_date_str: str,
    end_date_str: str,
    promo_code: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    category = listing["category"]
    unit_price = float(listing["price"])
    tier_map = TIER_MULTIPLIERS.get(category, {"Standard": 1.0})

    if tier_option not in tier_map:
        tier_option = next(iter(tier_map.keys()))
    multiplier = tier_map[tier_option]

    if quantity < 1 or quantity > 20:
        return None, "Quantity must be between 1 and 20."

    start_d = parse_iso_date(start_date_str)
    end_d = parse_iso_date(end_date_str)
    nights = 1

    if category == "hotel":
        if not start_d or not end_d or end_d <= start_d:
            return None, "Check-out date must be after check-in date."
        nights = max(1, (end_d - start_d).days)
        if nights > 60:
            return None, "Maximum stay length is 60 nights."
        base_amount = unit_price * multiplier * quantity * nights
    elif category == "flight":
        if not start_d:
            return None, "Please select a valid departure date."
        if end_d and end_d < start_d:
            return None, "Return date cannot be earlier than departure date."
        base_amount = unit_price * multiplier * quantity
    else:  # package
        if not start_d:
            return None, "Please select a valid start date."
        duration_days = safe_int(listing.get("metadata", {}).get("duration_days"), 5)
        end_d = start_d + timedelta(days=duration_days)
        nights = duration_days
        base_amount = unit_price * multiplier * quantity

    base_amount = round(base_amount, 2)

    discount_amount = 0.0
    applied_promo = ""
    promo_message = ""
    code = (promo_code or "").strip().upper()
    if code:
        rule = PROMO_CODES.get(code)
        if not rule:
            return None, f"Promo code '{code}' is invalid or expired."
        if category not in rule["categories"]:
            return None, f"Promo code '{code}' applies only to {', '.join(rule['categories'])} bookings."
        if base_amount < rule["min_subtotal"]:
            return None, f"Promo code '{code}' requires a minimum subtotal of ${rule['min_subtotal']:.0f}."
        discount_amount = min(base_amount * rule["discount_pct"], rule["max_discount"])
        discount_amount = round(discount_amount, 2)
        applied_promo = code
        promo_message = f"Applied {code}: {rule['label']}"

    taxable = max(0.0, base_amount - discount_amount)
    taxes_fees = round(taxable * TAX_FEE_RATE, 2)
    total_amount = round(taxable + taxes_fees, 2)

    return {
        "listing_id": listing["listing_id"],
        "category": category,
        "unit_price": unit_price,
        "tier_option": tier_option,
        "tier_multiplier": multiplier,
        "quantity": quantity,
        "nights": nights,
        "start_date": start_d.isoformat() if start_d else "",
        "end_date": end_d.isoformat() if end_d else "",
        "base_amount": base_amount,
        "promo_code": applied_promo,
        "promo_message": promo_message,
        "discount_amount": discount_amount,
        "taxes_fees": taxes_fees,
        "total_amount": total_amount,
        "currency": listing.get("currency", "USD"),
    }, None


def estimate_refund(booking: Dict[str, Any]) -> Tuple[float, float, str]:
    total = float(booking.get("total_amount", 0.0))
    start_d = parse_iso_date(booking.get("start_date", ""))
    if not start_d:
        return round(total * 0.75, 2), 75.0, "Standard refund (75%)"
    days_out = (start_d - date.today()).days
    if days_out > 7:
        return round(total, 2), 100.0, "Free cancellation (100% refund)"
    if days_out >= 2:
        return round(total * 0.75, 2), 75.0, "Partial refund (75% — 2–7 days prior)"
    return round(total * 0.50, 2), 50.0, "Late cancellation refund (50%)"


# ---------------------------------------------------------------------------
# Auth Decorators & Context Processor
# ---------------------------------------------------------------------------


def current_user() -> Optional[Dict[str, Any]]:
    uid = session.get("user_id")
    if not uid:
        return None
    user = store.get_user_by_id(uid)
    if not user:
        session.clear()
        return None
    return user


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required. Please sign in."}), 401
            return redirect(url_for("auth_page", next=request.path))
        return fn(*args, **kwargs)

    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required."}), 401
            return redirect(url_for("auth_page", next=request.path))
        if user.get("role") != "admin":
            if request.path.startswith("/api/"):
                return jsonify({"error": "Admin privileges required."}), 403
            return render_template("auth.html", error_message="Admin access required for this console."), 403
        return fn(*args, **kwargs)

    return wrapper


@app.context_processor
def inject_globals() -> Dict[str, Any]:
    user = current_user()
    unread_count = 0
    if user:
        notifs = store.list_notifications(user["user_id"], is_admin=(user.get("role") == "admin"))
        unread_count = sum(1 for n in notifs if not n.get("is_read"))
    return {
        "current_user": sanitize_user(user) if user else None,
        "storage_mode": store.mode,
        "aws_region": AWS_REGION,
        "unread_notifications": unread_count,
        "today_iso": date.today().isoformat(),
        "tomorrow_iso": (date.today() + timedelta(days=1)).isoformat(),
        "week_iso": (date.today() + timedelta(days=7)).isoformat(),
    }


# ---------------------------------------------------------------------------
# HTML Page Routes
# ---------------------------------------------------------------------------


@app.route("/")
def index():
    all_listings = [l for l in store.list_listings() if l.get("status") != "archived"]
    featured = [l for l in all_listings if l.get("is_featured")][:6]
    if len(featured) < 6:
        extras = [l for l in all_listings if l not in featured]
        featured.extend(extras[: 6 - len(featured)])

    counts = {
        "flight": sum(1 for l in all_listings if l["category"] == "flight"),
        "hotel": sum(1 for l in all_listings if l["category"] == "hotel"),
        "package": sum(1 for l in all_listings if l["category"] == "package"),
        "destinations": len({l.get("country", "") for l in all_listings if l.get("country")}),
    }
    return render_template(
        "index.html",
        featured_listings=featured,
        all_listings=all_listings,
        counts=counts,
        promos=PROMO_CODES,
    )


@app.route("/explore")
def explore():
    return render_template(
        "explore.html",
        initial_category=request.args.get("category", "all"),
        initial_query=request.args.get("q", ""),
        initial_origin=request.args.get("origin", ""),
    )


@app.route("/listing/<listing_id>")
def listing_detail(listing_id: str):
    listing = store.get_listing(listing_id)
    if not listing:
        abort(404)
    reviews = store.list_reviews(listing_id)
    tiers = TIER_MULTIPLIERS.get(listing["category"], {"Standard": 1.0})
    related = [
        l for l in store.list_listings()
        if l["listing_id"] != listing_id and l.get("category") == listing["category"]
    ][:3]
    return render_template(
        "listing_detail.html",
        listing=listing,
        reviews=reviews,
        tiers=tiers,
        related=related,
        promos=PROMO_CODES,
    )


@app.route("/bookings")
@login_required
def bookings_page():
    return render_template("bookings.html")


@app.route("/admin")
@admin_required
def admin_page():
    return render_template("admin.html", table_config=TABLE_CONFIG, sns_topic_configured=bool(SNS_TOPIC_ARN))


@app.route("/auth")
def auth_page():
    if current_user() and not request.args.get("switch"):
        return redirect(url_for("index"))
    return render_template("auth.html", next_url=request.args.get("next", "/"))


# ---------------------------------------------------------------------------
# System & Health API
# ---------------------------------------------------------------------------


@app.route("/api/health", methods=["GET"])
def api_health():
    return jsonify({
        "status": "ok",
        "app": "Travel Go",
        "storage_mode": store.mode,
        "requested_mode": REQUESTED_STORAGE_MODE,
        "aws_region": AWS_REGION,
        "boto3_installed": BOTO3_AVAILABLE,
        "dynamodb_tables": TABLE_CONFIG,
        "sns_mode": "aws_sns" if (store.mode == "aws" and SNS_TOPIC_ARN) else "local_simulated",
        "sns_topic_configured": bool(SNS_TOPIC_ARN),
        "aws_fallback_reason": store.aws_error if store.mode == "local" and REQUESTED_STORAGE_MODE != "local" else None,
        "timestamp": utc_now_iso(),
    })


# ---------------------------------------------------------------------------
# Auth APIs
# ---------------------------------------------------------------------------


@app.route("/api/auth/register", methods=["POST"])
def api_register():
    payload = request.get_json(silent=True) or {}
    full_name = str(payload.get("full_name", "")).strip()
    email = str(payload.get("email", "")).strip().lower()
    phone = str(payload.get("phone", "")).strip()
    password = str(payload.get("password", ""))

    if len(full_name) < 2:
        return jsonify({"error": "Please enter your full name."}), 400
    if not is_valid_email(email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters."}), 400
    if store.get_user_by_email(email):
        return jsonify({"error": "An account with this email already exists."}), 409

    user = {
        "user_id": generate_id("USR"),
        "full_name": full_name,
        "email": email,
        "phone": phone,
        "password_hash": generate_password_hash(password),
        "role": "traveler",
        "membership_tier": "Silver Explorer",
        "saved_listings": [],
        "created_at": utc_now_iso(),
    }
    store.put_user(user)
    session["user_id"] = user["user_id"]

    dispatch_notification(
        user_id=user["user_id"],
        event_type="WELCOME_USER",
        subject="Welcome to Travel Go — Enjoy 15% off with WELCOME15!",
        message=(
            f"Hi {full_name}, your Travel Go account is ready. Use promo code WELCOME15 on your "
            "first flight, hotel, or vacation package booking to save up to $250."
        ),
        recipient=email,
    )

    return jsonify({"user": sanitize_user(user), "message": "Account created successfully!"}), 201


@app.route("/api/auth/login", methods=["POST"])
def api_login():
    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email", "")).strip().lower()
    password = str(payload.get("password", ""))

    if not email or not password:
        return jsonify({"error": "Email and password are required."}), 400

    user = store.get_user_by_email(email)
    if not user or not check_password_hash(user.get("password_hash", ""), password):
        return jsonify({"error": "Invalid email or password."}), 401

    session["user_id"] = user["user_id"]
    return jsonify({"user": sanitize_user(user), "message": f"Welcome back, {user['full_name']}!"})


@app.route("/api/auth/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify({"message": "Signed out successfully."})


@app.route("/api/auth/me", methods=["GET"])
def api_me():
    user = current_user()
    if not user:
        return jsonify({"user": None})
    return jsonify({"user": sanitize_user(user)})


@app.route("/api/auth/wishlist/<listing_id>", methods=["POST"])
@login_required
def api_toggle_wishlist(listing_id: str):
    user = current_user()
    listing = store.get_listing(listing_id)
    if not listing:
        return jsonify({"error": "Listing not found."}), 404
    saved = list(user.get("saved_listings", []))
    if listing_id in saved:
        saved.remove(listing_id)
        action = "removed"
    else:
        saved.append(listing_id)
        action = "saved"
    user["saved_listings"] = saved
    store.put_user(user)
    return jsonify({"saved_listings": saved, "action": action})


# ---------------------------------------------------------------------------
# Listings APIs
# ---------------------------------------------------------------------------


@app.route("/api/listings", methods=["GET"])
def api_get_listings():
    items = store.list_listings()
    include_archived = request.args.get("include_archived") == "1"
    user = current_user()
    if not (include_archived and user and user.get("role") == "admin"):
        items = [l for l in items if l.get("status") != "archived"]

    category = request.args.get("category", "all").strip().lower()
    query = request.args.get("q", "").strip().lower()
    origin = request.args.get("origin", "").strip().lower()
    min_price = request.args.get("min_price")
    max_price = request.args.get("max_price")
    min_rating = request.args.get("min_rating")
    featured = request.args.get("featured")
    saved_only = request.args.get("saved") == "1"
    sort_by = request.args.get("sort", "featured").strip().lower()

    if category in VALID_CATEGORIES:
        items = [l for l in items if l.get("category") == category]
    if query:
        items = [
            l for l in items
            if query in " ".join([
                l.get("title", ""),
                l.get("destination", ""),
                l.get("country", ""),
                l.get("provider", ""),
                l.get("origin", ""),
                l.get("description", ""),
            ]).lower()
        ]
    if origin:
        items = [l for l in items if origin in l.get("origin", "").lower()]
    if min_price not in (None, ""):
        mp = safe_float(min_price, 0.0)
        items = [l for l in items if float(l.get("price", 0)) >= mp]
    if max_price not in (None, ""):
        xp = safe_float(max_price, 1e9)
        items = [l for l in items if float(l.get("price", 0)) <= xp]
    if min_rating not in (None, ""):
        mr = safe_float(min_rating, 0.0)
        items = [l for l in items if float(l.get("rating", 0)) >= mr]
    if featured == "1":
        items = [l for l in items if l.get("is_featured")]
    if saved_only and user:
        saved_ids = set(user.get("saved_listings", []))
        items = [l for l in items if l["listing_id"] in saved_ids]

    if sort_by == "price_asc":
        items.sort(key=lambda x: float(x.get("price", 0)))
    elif sort_by == "price_desc":
        items.sort(key=lambda x: float(x.get("price", 0)), reverse=True)
    elif sort_by == "rating":
        items.sort(key=lambda x: float(x.get("rating", 0)), reverse=True)
    else:
        items.sort(key=lambda x: (bool(x.get("is_featured")), float(x.get("rating", 0))), reverse=True)

    return jsonify({"listings": items, "total": len(items)})


@app.route("/api/listings/<listing_id>", methods=["GET"])
def api_get_listing(listing_id: str):
    listing = store.get_listing(listing_id)
    if not listing:
        return jsonify({"error": "Listing not found."}), 404
    reviews = store.list_reviews(listing_id)
    return jsonify({
        "listing": listing,
        "reviews": reviews,
        "tiers": TIER_MULTIPLIERS.get(listing["category"], {"Standard": 1.0}),
    })


@app.route("/api/listings", methods=["POST"])
@admin_required
def api_create_listing():
    payload = request.get_json(silent=True) or {}
    category = str(payload.get("category", "")).strip().lower()
    if category not in VALID_CATEGORIES:
        return jsonify({"error": "Category must be flight, hotel, or package."}), 400

    title = str(payload.get("title", "")).strip()
    provider = str(payload.get("provider", "")).strip()
    destination = str(payload.get("destination", "")).strip()
    if not title or not provider or not destination:
        return jsonify({"error": "Title, provider, and destination are required."}), 400

    price = safe_float(payload.get("price"), -1)
    if price <= 0:
        return jsonify({"error": "Price must be a positive number."}), 400

    total_units = safe_int(payload.get("total_units"), 10)
    available_units = safe_int(payload.get("available_units"), total_units)
    if total_units < 1 or available_units < 0:
        return jsonify({"error": "Units must be valid non-negative integers."}), 400

    prefix = {"flight": "FLT", "hotel": "HTL", "package": "PKG"}[category]
    default_img = {
        "flight": "/static/images/dest-tokyo.jpg",
        "hotel": "/static/images/dest-santorini.jpg",
        "package": "/static/images/dest-maldives.jpg",
    }[category]

    highlights = payload.get("highlights", [])
    if isinstance(highlights, str):
        highlights = [h.strip() for h in highlights.split(",") if h.strip()]

    amenities = payload.get("amenities", [])
    if isinstance(amenities, str):
        amenities = [a.strip() for a in amenities.split(",") if a.strip()]

    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    if category == "package" and "duration_days" not in metadata:
        metadata["duration_days"] = safe_int(payload.get("duration_days"), 5)

    listing = {
        "listing_id": generate_id(prefix),
        "category": category,
        "title": title,
        "provider": provider,
        "origin": str(payload.get("origin", "")).strip(),
        "destination": destination,
        "country": str(payload.get("country", "")).strip(),
        "description": str(payload.get("description", "")).strip() or f"Curated {category} experience in {destination}.",
        "price": round(price, 2),
        "original_price": round(safe_float(payload.get("original_price"), price * 1.2), 2),
        "currency": "USD",
        "available_units": available_units,
        "total_units": total_units,
        "rating": round(min(5.0, max(1.0, safe_float(payload.get("rating"), 4.7))), 1),
        "review_count": 0,
        "image_url": str(payload.get("image_url", "")).strip() or default_img,
        "highlights": highlights or ["Instant Confirmation", "Cloud E-Ticket", "24/7 Support"],
        "amenities": amenities or ["Flexible Dates", "Travel Protection Ready"],
        "metadata": metadata,
        "is_featured": bool(payload.get("is_featured", False)),
        "status": "active" if available_units > 0 else "sold_out",
        "created_at": utc_now_iso(),
        "updated_at": utc_now_iso(),
    }
    store.put_listing(listing)
    return jsonify({"listing": listing, "message": "Listing created successfully."}), 201


@app.route("/api/listings/<listing_id>", methods=["PUT"])
@admin_required
def api_update_listing(listing_id: str):
    existing = store.get_listing(listing_id)
    if not existing:
        return jsonify({"error": "Listing not found."}), 404

    payload = request.get_json(silent=True) or {}
    for field in ("title", "provider", "origin", "destination", "country", "description", "image_url", "status"):
        if field in payload and payload[field] is not None:
            existing[field] = str(payload[field]).strip()
    if "price" in payload:
        p = safe_float(payload["price"], -1)
        if p <= 0:
            return jsonify({"error": "Price must be greater than zero."}), 400
        existing["price"] = round(p, 2)
    if "original_price" in payload:
        existing["original_price"] = round(max(0.0, safe_float(payload["original_price"])), 2)
    if "available_units" in payload:
        existing["available_units"] = max(0, safe_int(payload["available_units"]))
    if "total_units" in payload:
        existing["total_units"] = max(1, safe_int(payload["total_units"]))
    if "is_featured" in payload:
        existing["is_featured"] = bool(payload["is_featured"])
    if "highlights" in payload:
        hl = payload["highlights"]
        existing["highlights"] = [h.strip() for h in hl.split(",") if h.strip()] if isinstance(hl, str) else hl
    if "amenities" in payload:
        am = payload["amenities"]
        existing["amenities"] = [a.strip() for a in am.split(",") if a.strip()] if isinstance(am, str) else am

    updated = store.put_listing(existing)
    return jsonify({"listing": updated, "message": "Listing updated successfully."})


@app.route("/api/listings/<listing_id>", methods=["DELETE"])
@admin_required
def api_delete_listing(listing_id: str):
    if not store.delete_listing(listing_id):
        return jsonify({"error": "Listing not found."}), 404
    return jsonify({"message": "Listing deleted successfully.", "listing_id": listing_id})


# ---------------------------------------------------------------------------
# Quotes & Bookings APIs
# ---------------------------------------------------------------------------


@app.route("/api/bookings/quote", methods=["POST"])
def api_booking_quote():
    payload = request.get_json(silent=True) or {}
    listing_id = str(payload.get("listing_id", "")).strip()
    listing = store.get_listing(listing_id)
    if not listing:
        return jsonify({"error": "Listing not found."}), 404

    quote, err = calculate_quote(
        listing=listing,
        quantity=safe_int(payload.get("quantity"), 1),
        tier_option=str(payload.get("tier_option", "")).strip(),
        start_date_str=str(payload.get("start_date", "")).strip(),
        end_date_str=str(payload.get("end_date", "")).strip(),
        promo_code=str(payload.get("promo_code", "")).strip(),
    )
    if err:
        return jsonify({"error": err}), 400
    quote["available_units"] = listing.get("available_units", 0)
    return jsonify({"quote": quote})


@app.route("/api/bookings", methods=["GET"])
@login_required
def api_list_bookings():
    user = current_user()
    is_admin = user.get("role") == "admin"
    scope_all = is_admin and request.args.get("scope") == "all"
    items = store.list_bookings(user_id=None if scope_all else user["user_id"])

    status_filter = request.args.get("status", "all").strip().lower()
    if status_filter in VALID_BOOKING_STATUSES:
        items = [b for b in items if b.get("booking_status") == status_filter]
    return jsonify({"bookings": items, "total": len(items)})


@app.route("/api/bookings/<booking_id>", methods=["GET"])
@login_required
def api_get_booking(booking_id: str):
    user = current_user()
    booking = store.get_booking(booking_id)
    if not booking:
        return jsonify({"error": "Booking not found."}), 404
    if user.get("role") != "admin" and booking.get("user_id") != user["user_id"]:
        return jsonify({"error": "Access denied."}), 403
    refund_amt, refund_pct, refund_policy = estimate_refund(booking)
    return jsonify({
        "booking": booking,
        "refund_estimate": {"amount": refund_amt, "percent": refund_pct, "policy": refund_policy},
    })


@app.route("/api/bookings", methods=["POST"])
@login_required
def api_create_booking():
    user = current_user()
    payload = request.get_json(silent=True) or {}
    listing_id = str(payload.get("listing_id", "")).strip()
    listing = store.get_listing(listing_id)
    if not listing:
        return jsonify({"error": "Selected listing does not exist."}), 404
    if listing.get("status") == "archived":
        return jsonify({"error": "This listing is no longer available."}), 400

    quantity = safe_int(payload.get("quantity"), 1)
    if listing.get("available_units", 0) < quantity:
        return jsonify({
            "error": f"Only {listing.get('available_units', 0)} units left for this option."
        }), 409

    quote, err = calculate_quote(
        listing=listing,
        quantity=quantity,
        tier_option=str(payload.get("tier_option", "")).strip(),
        start_date_str=str(payload.get("start_date", "")).strip(),
        end_date_str=str(payload.get("end_date", "")).strip(),
        promo_code=str(payload.get("promo_code", "")).strip(),
    )
    if err:
        return jsonify({"error": err}), 400

    # Reserve inventory
    updated_listing = store.adjust_listing_units(listing_id, -quantity)
    if updated_listing is None:
        return jsonify({"error": "Insufficient availability. Please reduce traveler/room count."}), 409

    booking_id = f"TG-{random.randint(100000, 999999)}"
    pnr_code = generate_pnr()
    payment_method = str(payload.get("payment_method", "Visa •••• 4242")).strip() or "Visa •••• 4242"

    booking = {
        "booking_id": booking_id,
        "user_id": user["user_id"],
        "user_name": str(payload.get("contact_name", "")).strip() or user["full_name"],
        "user_email": str(payload.get("contact_email", "")).strip() or user["email"],
        "user_phone": str(payload.get("contact_phone", "")).strip() or user.get("phone", ""),
        "listing_id": listing["listing_id"],
        "category": listing["category"],
        "listing_title": listing["title"],
        "provider": listing["provider"],
        "origin": listing.get("origin", ""),
        "destination": listing.get("destination", ""),
        "image_url": listing.get("image_url", ""),
        "start_date": quote["start_date"],
        "end_date": quote["end_date"],
        "quantity": quantity,
        "tier_option": quote["tier_option"],
        "special_requests": str(payload.get("special_requests", "")).strip(),
        "promo_code": quote["promo_code"],
        "base_amount": quote["base_amount"],
        "discount_amount": quote["discount_amount"],
        "taxes_fees": quote["taxes_fees"],
        "total_amount": quote["total_amount"],
        "payment_method": payment_method,
        "payment_status": "paid",
        "booking_status": "confirmed",
        "pnr_code": pnr_code,
        "created_at": utc_now_iso(),
        "updated_at": utc_now_iso(),
    }
    store.put_booking(booking)

    notif = dispatch_notification(
        user_id=user["user_id"],
        booking_id=booking_id,
        event_type="BOOKING_CONFIRMED",
        subject=f"Booking Confirmed: {listing['title']} (PNR: {pnr_code})",
        message=(
            f"Your {listing['category']} reservation {booking_id} with {listing['provider']} is confirmed "
            f"for {quote['start_date']} ({quantity} unit(s), {quote['tier_option']}). "
            f"Total charged: ${quote['total_amount']:,.2f}."
        ),
        recipient=booking["user_email"],
    )

    return jsonify({
        "booking": booking,
        "notification": notif,
        "remaining_units": updated_listing["available_units"],
        "message": f"Trip confirmed! Your PNR code is {pnr_code}.",
    }), 201


@app.route("/api/bookings/<booking_id>", methods=["PUT"])
@login_required
def api_modify_booking(booking_id: str):
    user = current_user()
    booking = store.get_booking(booking_id)
    if not booking:
        return jsonify({"error": "Booking not found."}), 404
    if user.get("role") != "admin" and booking.get("user_id") != user["user_id"]:
        return jsonify({"error": "Access denied."}), 403
    if booking.get("booking_status") in ("cancelled", "completed"):
        return jsonify({"error": f"Cannot modify a {booking['booking_status']} booking."}), 400

    listing = store.get_listing(booking["listing_id"])
    if not listing:
        return jsonify({"error": "Associated listing no longer exists."}), 404

    payload = request.get_json(silent=True) or {}
    new_qty = safe_int(payload.get("quantity"), booking["quantity"])
    new_tier = str(payload.get("tier_option", booking["tier_option"])).strip()
    new_start = str(payload.get("start_date", booking["start_date"])).strip()
    new_end = str(payload.get("end_date", booking["end_date"])).strip()
    new_requests = str(payload.get("special_requests", booking.get("special_requests", ""))).strip()

    qty_diff = new_qty - int(booking["quantity"])
    if qty_diff > 0:
        if listing.get("available_units", 0) < qty_diff:
            return jsonify({"error": f"Only {listing.get('available_units', 0)} additional units available."}), 409

    quote, err = calculate_quote(
        listing=listing,
        quantity=new_qty,
        tier_option=new_tier,
        start_date_str=new_start,
        end_date_str=new_end,
        promo_code=booking.get("promo_code", ""),
    )
    if err:
        return jsonify({"error": err}), 400

    if qty_diff != 0:
        res = store.adjust_listing_units(listing["listing_id"], -qty_diff)
        if res is None:
            return jsonify({"error": "Inventory changed; please try again."}), 409

    old_total = float(booking["total_amount"])
    booking.update({
        "start_date": quote["start_date"],
        "end_date": quote["end_date"],
        "quantity": new_qty,
        "tier_option": quote["tier_option"],
        "special_requests": new_requests,
        "base_amount": quote["base_amount"],
        "discount_amount": quote["discount_amount"],
        "taxes_fees": quote["taxes_fees"],
        "total_amount": quote["total_amount"],
    })
    store.put_booking(booking)

    diff = round(quote["total_amount"] - old_total, 2)
    diff_text = f"+${diff:,.2f} adjusted" if diff > 0 else (f"${abs(diff):,.2f} credited" if diff < 0 else "no price change")
    notif = dispatch_notification(
        user_id=booking["user_id"],
        booking_id=booking_id,
        event_type="BOOKING_MODIFIED",
        subject=f"Trip Modified: {booking['listing_title']} ({booking['pnr_code']})",
        message=(
            f"Booking {booking_id} has been updated to {quote['start_date']} "
            f"({new_qty} unit(s), {quote['tier_option']}). New total: ${quote['total_amount']:,.2f} ({diff_text})."
        ),
        recipient=booking["user_email"],
    )

    return jsonify({
        "booking": booking,
        "notification": notif,
        "message": "Booking updated and confirmation alert sent.",
    })


@app.route("/api/bookings/<booking_id>/cancel", methods=["POST"])
@login_required
def api_cancel_booking(booking_id: str):
    user = current_user()
    booking = store.get_booking(booking_id)
    if not booking:
        return jsonify({"error": "Booking not found."}), 404
    if user.get("role") != "admin" and booking.get("user_id") != user["user_id"]:
        return jsonify({"error": "Access denied."}), 403
    if booking.get("booking_status") == "cancelled":
        return jsonify({"error": "Booking is already cancelled."}), 400
    if booking.get("booking_status") == "completed":
        return jsonify({"error": "Completed trips cannot be cancelled."}), 400

    refund_amount, refund_pct, refund_policy = estimate_refund(booking)
    store.adjust_listing_units(booking["listing_id"], int(booking["quantity"]))

    booking["booking_status"] = "cancelled"
    booking["payment_status"] = "refunded" if refund_pct == 100 else "partial_refund"
    booking["refund_amount"] = refund_amount
    store.put_booking(booking)

    notif = dispatch_notification(
        user_id=booking["user_id"],
        booking_id=booking_id,
        event_type="BOOKING_CANCELLED",
        subject=f"Booking Cancelled: {booking['listing_title']} (PNR: {booking['pnr_code']})",
        message=(
            f"Your booking {booking_id} has been cancelled. {refund_policy}: "
            f"${refund_amount:,.2f} will be returned to {booking.get('payment_method', 'original method')}."
        ),
        recipient=booking["user_email"],
    )

    return jsonify({
        "booking": booking,
        "refund_amount": refund_amount,
        "refund_percent": refund_pct,
        "notification": notif,
        "message": f"Booking cancelled. Refund of ${refund_amount:,.2f} initiated.",
    })


@app.route("/api/bookings/<booking_id>/status", methods=["PATCH"])
@admin_required
def api_update_booking_status(booking_id: str):
    booking = store.get_booking(booking_id)
    if not booking:
        return jsonify({"error": "Booking not found."}), 404

    payload = request.get_json(silent=True) or {}
    new_status = str(payload.get("status", "")).strip().lower()
    if new_status not in VALID_BOOKING_STATUSES:
        return jsonify({"error": f"Status must be one of {', '.join(VALID_BOOKING_STATUSES)}."}), 400

    prev_status = booking["booking_status"]
    if prev_status == new_status:
        return jsonify({"booking": booking, "message": "Status unchanged."})

    # Release or re-reserve inventory when transitioning to/from cancelled
    if new_status == "cancelled" and prev_status != "cancelled":
        store.adjust_listing_units(booking["listing_id"], int(booking["quantity"]))
        booking["payment_status"] = "refunded"
    elif prev_status == "cancelled" and new_status != "cancelled":
        res = store.adjust_listing_units(booking["listing_id"], -int(booking["quantity"]))
        if res is None:
            return jsonify({"error": "Insufficient inventory to reinstate booking."}), 409
        booking["payment_status"] = "paid"

    booking["booking_status"] = new_status
    store.put_booking(booking)

    notif = dispatch_notification(
        user_id=booking["user_id"],
        booking_id=booking_id,
        event_type="STATUS_UPDATED",
        subject=f"Trip Status Updated: {new_status.replace('_', ' ').title()} ({booking['pnr_code']})",
        message=(
            f"Your booking {booking_id} for {booking['listing_title']} moved from "
            f"{prev_status.replace('_', ' ')} to {new_status.replace('_', ' ')}."
        ),
        recipient=booking["user_email"],
    )

    return jsonify({"booking": booking, "notification": notif, "message": "Booking status updated."})


# ---------------------------------------------------------------------------
# Reviews APIs
# ---------------------------------------------------------------------------


@app.route("/api/listings/<listing_id>/reviews", methods=["GET"])
def api_get_reviews(listing_id: str):
    return jsonify({"reviews": store.list_reviews(listing_id)})


@app.route("/api/listings/<listing_id>/reviews", methods=["POST"])
@login_required
def api_post_review(listing_id: str):
    user = current_user()
    listing = store.get_listing(listing_id)
    if not listing:
        return jsonify({"error": "Listing not found."}), 404

    payload = request.get_json(silent=True) or {}
    rating = safe_int(payload.get("rating"), 0)
    title = str(payload.get("title", "")).strip()
    comment = str(payload.get("comment", "")).strip()

    if rating < 1 or rating > 5:
        return jsonify({"error": "Rating must be between 1 and 5 stars."}), 400
    if len(comment) < 8:
        return jsonify({"error": "Please write at least 8 characters in your review."}), 400

    review = {
        "listing_id": listing_id,
        "review_id": generate_id("REV"),
        "user_id": user["user_id"],
        "user_name": user["full_name"],
        "rating": rating,
        "title": title or f"{rating}-Star Experience",
        "comment": comment,
        "travel_date": str(payload.get("travel_date", date.today().isoformat()))[:10],
        "created_at": utc_now_iso(),
    }
    store.put_review(review)

    # Recalculate listing rating average
    all_reviews = store.list_reviews(listing_id)
    avg = sum(float(r["rating"]) for r in all_reviews) / len(all_reviews)
    listing["rating"] = round(avg, 1)
    listing["review_count"] = len(all_reviews)
    store.put_listing(listing)

    return jsonify({"review": review, "listing_rating": listing["rating"], "review_count": listing["review_count"]}), 201


# ---------------------------------------------------------------------------
# Notifications & Admin Analytics APIs
# ---------------------------------------------------------------------------


@app.route("/api/notifications", methods=["GET"])
@login_required
def api_get_notifications():
    user = current_user()
    items = store.list_notifications(user["user_id"], is_admin=(user.get("role") == "admin"))
    unread = sum(1 for n in items if not n.get("is_read"))
    return jsonify({"notifications": items, "unread_count": unread})


@app.route("/api/notifications/<notification_id>/read", methods=["POST"])
@login_required
def api_mark_read(notification_id: str):
    user = current_user()
    ok = store.mark_notification_read(notification_id, user["user_id"], is_admin=(user.get("role") == "admin"))
    if not ok:
        return jsonify({"error": "Notification not found."}), 404
    return jsonify({"message": "Marked as read."})


@app.route("/api/notifications/read-all", methods=["POST"])
@login_required
def api_mark_all_read():
    user = current_user()
    updated = store.mark_all_notifications_read(user["user_id"], is_admin=(user.get("role") == "admin"))
    return jsonify({"updated": updated, "message": f"{updated} notifications marked as read."})


@app.route("/api/admin/advisory", methods=["POST"])
@admin_required
def api_send_advisory():
    payload = request.get_json(silent=True) or {}
    subject = str(payload.get("subject", "")).strip()
    message = str(payload.get("message", "")).strip()
    if len(subject) < 4 or len(message) < 10:
        return jsonify({"error": "Please provide a clear subject and advisory message."}), 400

    notif = dispatch_notification(
        user_id="ALL",
        event_type="TRAVEL_ADVISORY",
        subject=subject,
        message=message,
        recipient="all-subscribers@travelgo-sns",
    )
    return jsonify({"notification": notif, "message": "Travel advisory broadcast dispatched!"}), 201


@app.route("/api/admin/stats", methods=["GET"])
@admin_required
def api_admin_stats():
    listings = store.list_listings()
    bookings = store.list_bookings()
    notifications = store.list_notifications(is_admin=True)

    active_bookings = [b for b in bookings if b.get("booking_status") != "cancelled"]
    total_revenue = round(sum(float(b.get("total_amount", 0)) for b in active_bookings), 2)

    rev_by_cat = {"flight": 0.0, "hotel": 0.0, "package": 0.0}
    count_by_cat = {"flight": 0, "hotel": 0, "package": 0}
    for b in active_bookings:
        cat = b.get("category", "flight")
        rev_by_cat[cat] = round(rev_by_cat.get(cat, 0.0) + float(b.get("total_amount", 0)), 2)
        count_by_cat[cat] = count_by_cat.get(cat, 0) + 1

    status_counts = {s: 0 for s in VALID_BOOKING_STATUSES}
    for b in bookings:
        s = b.get("booking_status", "confirmed")
        status_counts[s] = status_counts.get(s, 0) + 1

    low_inventory = [
        {"listing_id": l["listing_id"], "title": l["title"], "category": l["category"], "available_units": l["available_units"]}
        for l in listings
        if l.get("status") != "archived" and int(l.get("available_units", 0)) <= 10
    ]

    return jsonify({
        "kpis": {
            "total_revenue": total_revenue,
            "total_bookings": len(bookings),
            "active_bookings": len(active_bookings),
            "total_listings": len([l for l in listings if l.get("status") != "archived"]),
            "total_users": store.count_users(),
            "notifications_sent": len(notifications),
            "avg_booking_value": round(total_revenue / len(active_bookings), 2) if active_bookings else 0.0,
        },
        "revenue_by_category": rev_by_cat,
        "bookings_by_category": count_by_cat,
        "bookings_by_status": status_counts,
        "low_inventory": low_inventory,
        "cloud_status": {
            "storage_mode": store.mode,
            "aws_region": AWS_REGION,
            "sns_mode": "Amazon SNS" if (store.mode == "aws" and SNS_TOPIC_ARN) else "Local Simulation",
            "tables": TABLE_CONFIG,
        },
    })


# ---------------------------------------------------------------------------
# Error Handlers
# ---------------------------------------------------------------------------


@app.errorhandler(404)
def handle_404(exc):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Endpoint or resource not found."}), 404
    return render_template("index.html", featured_listings=store.list_listings()[:6], all_listings=store.list_listings(), counts={"flight": 4, "hotel": 4, "package": 4, "destinations": 5}, promos=PROMO_CODES, not_found_banner=True), 404


@app.errorhandler(500)
def handle_500(exc):
    logger.exception("Unhandled server error: %s", exc)
    if request.path.startswith("/api/"):
        return jsonify({"error": "Internal server error. Please try again."}), 500
    return "Internal Server Error — Please check server logs.", 500


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    port = safe_int(os.getenv("PORT"), 5000)
    debug = os.getenv("FLASK_ENV", "development").lower() == "development"
    logger.info("Starting Travel Go on http://127.0.0.1:%d [mode=%s]", port, store.mode)
    app.run(host="127.0.0.1", port=port, debug=debug, use_reloader=False)
