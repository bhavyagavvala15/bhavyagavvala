"""
Movie Magic: Smart Movie Ticket Booking System
Single-file Flask Backend supporting both:
  - AWS Mode (Amazon DynamoDB + Amazon SNS via Boto3 & EC2 IAM Instance Profile)
  - Local Demo Mode (Persistent JSON storage in instance/demo_data.json + simulated SNS)

Security note: Zero hardcoded AWS credentials. Boto3 uses the default credential provider chain.
"""

from __future__ import annotations

import copy
import datetime as dt
import functools
import json
import logging
import os
import re
import secrets
import sys
import threading
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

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

# Optional python-dotenv loading for local non-secret configuration
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

# AWS SDK (Boto3) - always imported when installed
try:
    import boto3
    from boto3.dynamodb.conditions import Attr
    from botocore.exceptions import (
        BotoCoreError,
        ClientError,
        EndpointConnectionError,
        NoCredentialsError,
    )

    BOTO3_AVAILABLE = True
except ImportError:
    boto3 = None
    Attr = None
    BotoCoreError = Exception
    ClientError = Exception
    EndpointConnectionError = Exception
    NoCredentialsError = Exception
    BOTO3_AVAILABLE = False


# =============================================================================
# Configuration & Constants
# =============================================================================

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
LOCAL_DATA_FILE = INSTANCE_DIR / "demo_data.json"

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("movie_magic")

AWS_REGION = os.getenv("AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "ap-south-1"))
USERS_TABLE_NAME = os.getenv("DYNAMODB_USERS_TABLE", "MovieMagicUsers")
MOVIES_TABLE_NAME = os.getenv("DYNAMODB_MOVIES_TABLE", "MovieMagicMovies")
SHOWS_TABLE_NAME = os.getenv("DYNAMODB_SHOWS_TABLE", "MovieMagicShows")
BOOKINGS_TABLE_NAME = os.getenv("DYNAMODB_BOOKINGS_TABLE", "MovieMagicBookings")
NOTIFICATIONS_TABLE_NAME = os.getenv(
    "DYNAMODB_NOTIFICATIONS_TABLE", "MovieMagicNotifications"
)
SNS_TOPIC_ARN = os.getenv("SNS_TOPIC_ARN", "").strip()
APP_MODE_CONFIG = os.getenv("APP_MODE", "local").strip().lower()
USE_AWS_FLAG = os.getenv("USE_AWS", "false").strip().lower() in ("1", "true", "yes")

CITIES = ["Mumbai", "Bengaluru", "Hyderabad", "Delhi NCR", "Chennai"]

SEAT_ROWS = [
    {"row": "A", "tier": "regular", "label": "Silver"},
    {"row": "B", "tier": "regular", "label": "Silver"},
    {"row": "C", "tier": "executive", "label": "Gold"},
    {"row": "D", "tier": "executive", "label": "Gold"},
    {"row": "E", "tier": "executive", "label": "Gold"},
    {"row": "F", "tier": "executive", "label": "Gold"},
    {"row": "G", "tier": "vip", "label": "Platinum Recliner"},
    {"row": "H", "tier": "vip", "label": "Platinum Recliner"},
]
SEATS_PER_ROW = 10
TOTAL_SEATS_DEFAULT = len(SEAT_ROWS) * SEATS_PER_ROW
MAX_SEATS_PER_BOOKING = 8
CONVENIENCE_FEE_PER_SEAT = 28

PROMO_CODES = {
    "MAGIC20": {
        "code": "MAGIC20",
        "type": "percent",
        "value": 20,
        "max_discount": 150,
        "min_amount": 200,
        "min_seats": 1,
        "description": "20% off ticket subtotal (up to ₹150)",
    },
    "FIRST100": {
        "code": "FIRST100",
        "type": "flat",
        "value": 100,
        "max_discount": 100,
        "min_amount": 350,
        "min_seats": 1,
        "description": "Flat ₹100 off on bookings of ₹350+",
    },
    "WEEKEND50": {
        "code": "WEEKEND50",
        "type": "flat",
        "value": 50,
        "max_discount": 50,
        "min_amount": 250,
        "min_seats": 2,
        "description": "Flat ₹50 off when booking 2+ seats",
    },
}

THEATRES = [
    {
        "theatre_id": "th-mum-1",
        "name": "CinePlex IMAX Phoenix",
        "city": "Mumbai",
        "address": "Lower Parel, Mumbai",
        "amenities": ["IMAX Laser", "Dolby Atmos", "Recliner", "Food Court"],
    },
    {
        "theatre_id": "th-mum-2",
        "name": "Aurora Luxe Bandra",
        "city": "Mumbai",
        "address": "Linking Road, Bandra West",
        "amenities": ["4DX", "Dolby 7.1", "Valet Parking"],
    },
    {
        "theatre_id": "th-blr-1",
        "name": "Luxe Arena Orion",
        "city": "Bengaluru",
        "address": "Rajajinagar, Bengaluru",
        "amenities": ["IMAX", "Dolby Atmos", "VIP Lounge"],
    },
    {
        "theatre_id": "th-blr-2",
        "name": "Starlight Screens Indiranagar",
        "city": "Bengaluru",
        "address": "100 Feet Road, Indiranagar",
        "amenities": ["Laser 4K", "Recliner", "Gourmet Café"],
    },
    {
        "theatre_id": "th-hyd-1",
        "name": "Prism Dolby Banjara",
        "city": "Hyderabad",
        "address": "Road No. 12, Banjara Hills",
        "amenities": ["Dolby Atmos", "IMAX", "Free Wi-Fi"],
    },
    {
        "theatre_id": "th-hyd-2",
        "name": "Celeste Multiplex Gachibowli",
        "city": "Hyderabad",
        "address": "Financial District, Gachibowli",
        "amenities": ["4K Projection", "Recliner", "EV Charging"],
    },
    {
        "theatre_id": "th-del-1",
        "name": "Grand Reel Cyberhub",
        "city": "Delhi NCR",
        "address": "DLF CyberHub, Gurugram",
        "amenities": ["IMAX Laser", "Dolby Atmos", "Gold Class"],
    },
    {
        "theatre_id": "th-chn-1",
        "name": "Starlight Screens Marina",
        "city": "Chennai",
        "address": "Express Avenue, Royapettah",
        "amenities": ["Dolby Atmos", "4K Laser", "Recliner"],
    },
]


# =============================================================================
# Helpers
# =============================================================================


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def clean_str(value: Any, max_len: int = 500) -> str:
    return str(value or "").strip()[:max_len]


def is_valid_email(email: str) -> bool:
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email or ""))


def to_python(obj: Any) -> Any:
    """Recursively convert DynamoDB Decimal/set objects to JSON-serializable Python types."""
    if isinstance(obj, list):
        return [to_python(x) for x in obj]
    if isinstance(obj, dict):
        return {k: to_python(v) for k, v in obj.items()}
    if isinstance(obj, set):
        return sorted(to_python(x) for x in obj)
    if isinstance(obj, Decimal):
        if obj % 1 == 0:
            return int(obj)
        return float(obj)
    return obj


def to_dynamodb(obj: Any) -> Any:
    """Recursively convert Python floats to Decimal for DynamoDB compatibility."""
    if isinstance(obj, list):
        return [to_dynamodb(x) for x in obj]
    if isinstance(obj, dict):
        return {k: to_dynamodb(v) for k, v in obj.items()}
    if isinstance(obj, float):
        return Decimal(str(round(obj, 2)))
    return obj


def seat_tier_for_code(seat_code: str) -> dict[str, str] | None:
    if not seat_code or len(seat_code) < 2:
        return None
    row_letter = seat_code[0].upper()
    try:
        num = int(seat_code[1:])
    except ValueError:
        return None
    if num < 1 or num > SEATS_PER_ROW:
        return None
    for row_info in SEAT_ROWS:
        if row_info["row"] == row_letter:
            return row_info
    return None


def compute_show_availability(show: dict[str, Any]) -> dict[str, Any]:
    total = int(show.get("total_seats", TOTAL_SEATS_DEFAULT))
    booked = list(show.get("booked_seats", []))
    available = max(0, total - len(booked))
    pct = round((len(booked) / total) * 100) if total else 100
    if available == 0:
        label = "Sold Out"
        badge = "sold_out"
    elif pct >= 75:
        label = "Almost Full"
        badge = "almost_full"
    elif pct >= 45:
        label = "Filling Fast"
        badge = "filling_fast"
    else:
        label = "Available"
        badge = "available"
    return {
        "total_seats": total,
        "booked_count": len(booked),
        "available_seats": available,
        "occupancy_pct": pct,
        "availability_label": label,
        "availability_badge": badge,
    }


def evaluate_promo(code_raw: str, subtotal: float, seat_count: int) -> dict[str, Any]:
    code = (code_raw or "").strip().upper()
    if not code:
        return {"valid": False, "discount": 0, "message": "Please enter a promo code."}
    promo = PROMO_CODES.get(code)
    if not promo:
        return {"valid": False, "discount": 0, "message": f"Promo code '{code}' is invalid."}
    if seat_count < promo["min_seats"]:
        return {
            "valid": False,
            "discount": 0,
            "message": f"{code} requires at least {promo['min_seats']} seats.",
        }
    if subtotal < promo["min_amount"]:
        return {
            "valid": False,
            "discount": 0,
            "message": f"{code} requires a minimum ticket subtotal of ₹{promo['min_amount']}.",
        }
    if promo["type"] == "percent":
        discount = round((subtotal * promo["value"]) / 100)
        discount = min(discount, promo["max_discount"])
    else:
        discount = min(promo["value"], subtotal)
    return {
        "valid": True,
        "code": code,
        "discount": int(discount),
        "description": promo["description"],
        "message": f"{code} applied! You save ₹{int(discount)}.",
    }


def build_seed_dataset() -> dict[str, Any]:
    """Generate realistic, domain-specific Movie Magic seed data with dynamic dates."""
    today = dt.date.today()

    users = [
        {
            "user_id": "usr-customer-1",
            "full_name": "Arjun Mehta",
            "email": "arjun@moviemagic.demo",
            "phone": "+91 98201 44512",
            "city": "Mumbai",
            "password_hash": generate_password_hash("Movie@123"),
            "role": "customer",
            "created_at": now_iso(),
        },
        {
            "user_id": "usr-admin-1",
            "full_name": "Priya Nair",
            "email": "admin@moviemagic.demo",
            "phone": "+91 98450 88210",
            "city": "Bengaluru",
            "password_hash": generate_password_hash("Admin@123"),
            "role": "admin",
            "created_at": now_iso(),
        },
    ]

    movies = [
        {
            "movie_id": "mov-001",
            "title": "Astral Horizon",
            "tagline": "Beyond the edge of the known sky lies humanity's last hope.",
            "genre": ["Sci-Fi", "Adventure"],
            "language": ["English", "Hindi"],
            "formats": ["IMAX 3D", "2D", "Dolby Atmos"],
            "duration_mins": 148,
            "rating": 9.1,
            "votes": "48.2K",
            "certificate": "UA",
            "release_date": (today - dt.timedelta(days=5)).isoformat(),
            "status": "now_showing",
            "poster_url": "/static/images/astral_horizon.jpg",
            "director": "Vikramaditya Rao",
            "cast": ["Rohan Kapoor", "Maya Sen", "Daniel Brooks", "Ananya Iyer"],
            "synopsis": (
                "When a deep-space beacon awakens near a dying ringed giant, Commander Tara "
                "leads a daring voyage through a shimmering wormhole to decode a message that "
                "could rewrite Earth's future."
            ),
            "base_price": 220,
            "featured": True,
        },
        {
            "movie_id": "mov-002",
            "title": "Shadow Protocol",
            "tagline": "Every ally is a suspect. Every shadow keeps a secret.",
            "genre": ["Action", "Thriller"],
            "language": ["Hindi", "English"],
            "formats": ["Dolby Atmos", "2D", "4DX"],
            "duration_mins": 136,
            "rating": 8.7,
            "votes": "36.5K",
            "certificate": "UA",
            "release_date": (today - dt.timedelta(days=8)).isoformat(),
            "status": "now_showing",
            "poster_url": "/static/images/shadow_protocol.jpg",
            "director": "Kabir Malhotra",
            "cast": ["Dev Sharma", "Elena Vance", "Siddharth Menon", "Zoya Khan"],
            "synopsis": (
                "After a covert satellite key vanishes across three rain-soaked skylines, "
                "a disavowed intelligence analyst has 24 hours to outsmart a rogue syndicate "
                "before the city goes dark."
            ),
            "base_price": 200,
            "featured": True,
        },
        {
            "movie_id": "mov-003",
            "title": "Monsoon Melodies",
            "tagline": "Some love stories begin when the first raindrops fall.",
            "genre": ["Romance", "Musical"],
            "language": ["Hindi", "Tamil"],
            "formats": ["2D", "Dolby Atmos"],
            "duration_mins": 142,
            "rating": 8.9,
            "votes": "29.4K",
            "certificate": "U",
            "release_date": (today - dt.timedelta(days=3)).isoformat(),
            "status": "now_showing",
            "poster_url": "/static/images/monsoon_melodies.jpg",
            "director": "Meera Krishnan",
            "cast": ["Aarav Deshmukh", "Nandini Bose", "Karthik Nair", "Riya Verma"],
            "synopsis": (
                "In a lantern-lit coastal town, a restless violinist and an archivist restoring "
                "forgotten cinema scores cross paths every monsoon season, turning old vinyl "
                "memories into an unforgettable duet."
            ),
            "base_price": 180,
            "featured": True,
        },
        {
            "movie_id": "mov-004",
            "title": "The Last Archivist",
            "tagline": "History remembers the victors. The vault keeps the truth.",
            "genre": ["Mystery", "Drama"],
            "language": ["English"],
            "formats": ["2D"],
            "duration_mins": 129,
            "rating": 8.4,
            "votes": "14.8K",
            "certificate": "UA",
            "release_date": (today - dt.timedelta(days=12)).isoformat(),
            "status": "now_showing",
            "poster_url": "/static/images/last_archivist.jpg",
            "director": "Clara Whitfield",
            "cast": ["Arthur Pendelton", "Diya Chatterjee", "Julian Hart"],
            "synopsis": (
                "Inside a towering candlelit library destined for demolition, a young historian "
                "uncovers a brass cipher key hidden inside a century-old ledger that links four "
                "famous disappearances."
            ),
            "base_price": 180,
            "featured": False,
        },
        {
            "movie_id": "mov-005",
            "title": "Skyward",
            "tagline": "Pack your courage. The clouds are waiting.",
            "genre": ["Animation", "Family"],
            "language": ["English", "Hindi", "Telugu"],
            "formats": ["3D", "2D"],
            "duration_mins": 108,
            "rating": 8.8,
            "votes": "22.1K",
            "certificate": "U",
            "release_date": (today - dt.timedelta(days=2)).isoformat(),
            "status": "now_showing",
            "poster_url": "/static/images/skyward.jpg",
            "director": "Nikhil Joshi",
            "cast": ["Aditi Rao (Voice)", "Liam Foster (Voice)", "Samir Patel (Voice)"],
            "synopsis": (
                "A spirited twelve-year-old inventor repairs her grandfather's wooden skyship "
                "and sets sail above sunlit cloud islands alongside a glowing origami bird to "
                "find the lost Wind Lighthouse."
            ),
            "base_price": 160,
            "featured": True,
        },
        {
            "movie_id": "mov-006",
            "title": "Velvet Thunder",
            "tagline": "At 330 km/h, every heartbeat decides the championship.",
            "genre": ["Sports", "Drama"],
            "language": ["English", "Hindi"],
            "formats": ["IMAX 3D", "Dolby Atmos", "2D"],
            "duration_mins": 134,
            "rating": 8.6,
            "votes": "19.7K",
            "certificate": "UA",
            "release_date": (today + dt.timedelta(days=10)).isoformat(),
            "status": "coming_soon",
            "poster_url": "/static/images/velvet_thunder.jpg",
            "director": "Siddharth Roy",
            "cast": ["Ishaan Gill", "Marcus Reid", "Tara Kulkarni"],
            "synopsis": (
                "An underdog engineering team gambles everything on a radical wet-weather chassis "
                "for the final twilight grand prix—forcing two rival drivers to trust one another "
                "before the checkered flag."
            ),
            "base_price": 210,
            "featured": False,
        },
    ]

    shows: list[dict[str, Any]] = []
    show_idx = 1

    # Generate 4 days of dynamic showtimes across all 5 cities for now_showing movies
    date_offsets = [0, 1, 2, 3]
    sample_times_by_movie = {
        "mov-001": [("10:30 AM", "IMAX 3D", "Screen 1 - IMAX"), ("02:15 PM", "2D", "Screen 3"), ("07:30 PM", "IMAX 3D", "Screen 1 - IMAX"), ("10:15 PM", "Dolby Atmos", "Screen 2")],
        "mov-002": [("11:15 AM", "2D", "Screen 4"), ("03:45 PM", "Dolby Atmos", "Screen 2"), ("08:00 PM", "4DX", "Screen 5 - 4DX")],
        "mov-003": [("12:00 PM", "2D", "Screen 3"), ("04:30 PM", "Dolby Atmos", "Screen 2"), ("07:00 PM", "2D", "Screen 4")],
        "mov-004": [("01:15 PM", "2D", "Screen 6"), ("06:15 PM", "2D", "Screen 6")],
        "mov-005": [("10:00 AM", "3D", "Screen 4"), ("01:00 PM", "3D", "Screen 4"), ("04:00 PM", "2D", "Screen 3")],
    }

    # Realistic pre-booked patterns so the seat maps demonstrate varied availability
    prebooked_patterns = [
        ["D4", "D5", "D6", "E4", "E5", "E6", "E7", "F5", "F6", "G3", "G4", "C4", "C5"],
        ["C3", "C4", "D5", "D6", "E3", "E4", "E5", "E6", "E7", "E8", "F4", "F5", "F6", "F7", "G5", "G6", "H5", "H6", "D3", "D4", "D7", "D8", "C5", "C6", "C7", "B5", "B6", "A4", "A5", "B3", "B4", "B7", "B8", "F3", "F8", "G7", "G8", "H3", "H4", "H7"],
        ["E5", "E6", "F5", "F6", "G5", "G6"],
        ["A1", "A2", "B4", "B5", "C5", "C6", "D4", "D5", "D6", "D7", "E4", "E5", "E6", "E7", "F4", "F5", "F6", "G4", "G5", "G6", "G7", "H5", "H6"],
    ]

    for day_offset in date_offsets:
        show_date = (today + dt.timedelta(days=day_offset)).isoformat()
        for movie in movies:
            if movie["status"] != "now_showing":
                continue
            time_slots = sample_times_by_movie.get(movie["movie_id"], [])
            for th_idx, theatre in enumerate(THEATRES):
                # Keep catalog rich yet crisp: select 2-3 showtimes per theatre on day 0/1, 2 on later days
                selected_slots = time_slots if (day_offset <= 1 and th_idx % 2 == 0) else time_slots[:2]
                for slot_idx, (show_time, fmt, screen_name) in enumerate(selected_slots):
                    # Format pricing bump for premium formats
                    bump = 90 if "IMAX" in fmt else (60 if fmt in ("4DX", "Dolby Atmos") else (40 if fmt == "3D" else 0))
                    regular_price = movie["base_price"] + bump - 40
                    exec_price = movie["base_price"] + bump + 60
                    vip_price = movie["base_price"] + bump + 200
                    # Ensure minimum sensible prices
                    regular_price = max(140, regular_price)
                    exec_price = max(220, exec_price)
                    vip_price = max(360, vip_price)

                    pattern = prebooked_patterns[(show_idx + th_idx + slot_idx) % len(prebooked_patterns)]
                    # Make prime evening shows fuller
                    if "07:" in show_time or "08:" in show_time:
                        booked = list(pattern)
                    else:
                        booked = list(pattern[: max(4, len(pattern) // 2)])

                    shows.append(
                        {
                            "show_id": f"shw-{show_idx:04d}",
                            "movie_id": movie["movie_id"],
                            "theatre_id": theatre["theatre_id"],
                            "theatre_name": theatre["name"],
                            "city": theatre["city"],
                            "theatre_address": theatre["address"],
                            "screen_name": screen_name,
                            "show_date": show_date,
                            "show_time": show_time,
                            "format": fmt,
                            "language": movie["language"][0],
                            "total_seats": TOTAL_SEATS_DEFAULT,
                            "booked_seats": sorted(set(booked)),
                            "seat_prices": {
                                "regular": regular_price,
                                "executive": exec_price,
                                "vip": vip_price,
                            },
                            "status": "ACTIVE",
                            "version": 1,
                        }
                    )
                    show_idx += 1

    # Seed one sample confirmed booking for the demo customer account so My Bookings looks great immediately
    sample_show = next((s for s in shows if s["city"] == "Mumbai" and s["movie_id"] == "mov-001"), shows[0])
    for sc in ("E5", "E6"):
        if sc not in sample_show["booked_seats"]:
            sample_show["booked_seats"].append(sc)
    sample_show["booked_seats"].sort()

    sample_subtotal = sample_show["seat_prices"]["executive"] * 2
    sample_fee = CONVENIENCE_FEE_PER_SEAT * 2
    sample_total = sample_subtotal + sample_fee
    sample_booking_id = "MM-2026-DEMO01"

    bookings = [
        {
            "booking_id": sample_booking_id,
            "user_id": "usr-customer-1",
            "user_name": "Arjun Mehta",
            "user_email": "arjun@moviemagic.demo",
            "user_phone": "+91 98201 44512",
            "show_id": sample_show["show_id"],
            "movie_id": "mov-001",
            "movie_title": "Astral Horizon",
            "poster_url": "/static/images/astral_horizon.jpg",
            "theatre_name": sample_show["theatre_name"],
            "city": sample_show["city"],
            "screen_name": sample_show["screen_name"],
            "show_date": sample_show["show_date"],
            "show_time": sample_show["show_time"],
            "format": sample_show["format"],
            "language": sample_show["language"],
            "seats": ["E5", "E6"],
            "seat_details": [
                {"seat": "E5", "tier": "Gold", "price": sample_show["seat_prices"]["executive"]},
                {"seat": "E6", "tier": "Gold", "price": sample_show["seat_prices"]["executive"]},
            ],
            "subtotal": sample_subtotal,
            "convenience_fee": sample_fee,
            "discount": 0,
            "promo_code": "",
            "total_amount": sample_total,
            "payment_method": "UPI",
            "status": "CONFIRMED",
            "booking_time": now_iso(),
            "sns_status": "SIMULATED",
            "sns_message_id": "sim-sns-demo-0001",
        }
    ]

    notifications = [
        {
            "notification_id": "ntf-demo-0001",
            "event_type": "BOOKING_CONFIRMED",
            "recipient": "arjun@moviemagic.demo",
            "subject": f"Movie Magic Ticket Confirmed — Astral Horizon ({sample_booking_id})",
            "message": (
                f"Hello Arjun Mehta,\n\n"
                f"Your booking is CONFIRMED!\n"
                f"Booking ID: {sample_booking_id}\n"
                f"Movie: Astral Horizon ({sample_show['format']} - {sample_show['language']})\n"
                f"Theatre: {sample_show['theatre_name']}, {sample_show['city']}\n"
                f"Screen: {sample_show['screen_name']}\n"
                f"Date & Time: {sample_show['show_date']} at {sample_show['show_time']}\n"
                f"Seats: E5, E6\n"
                f"Total Paid: ₹{sample_total}\n\n"
                f"Please arrive 15 minutes before showtime and show your digital e-pass at entry.\n"
                f"Enjoy the magic of cinema!"
            ),
            "booking_id": sample_booking_id,
            "delivery_mode": "SIMULATED_LOCAL_SNS",
            "message_id": "sim-sns-demo-0001",
            "status": "DELIVERED",
            "timestamp": now_iso(),
        }
    ]

    return {
        "users": users,
        "movies": movies,
        "shows": shows,
        "bookings": bookings,
        "notifications": notifications,
    }


# =============================================================================
# Notification Formatting (Shared by Local SNS Simulator & AWS SNS)
# =============================================================================


def format_booking_confirmation_email(booking: dict[str, Any]) -> tuple[str, str]:
    subject = f"Movie Magic Ticket Confirmed — {booking['movie_title']} ({booking['booking_id']})"
    seats_text = ", ".join(booking["seats"])
    message = (
        f"Hello {booking['user_name']},\n\n"
        f"Your movie tickets are CONFIRMED! Thank you for booking with Movie Magic.\n\n"
        f"----------------------------------------\n"
        f"Booking ID   : {booking['booking_id']}\n"
        f"Movie        : {booking['movie_title']} ({booking.get('format', '2D')} • {booking.get('language', 'English')})\n"
        f"Theatre      : {booking['theatre_name']}, {booking['city']}\n"
        f"Screen       : {booking['screen_name']}\n"
        f"Date & Time  : {booking['show_date']} at {booking['show_time']}\n"
        f"Seats        : {seats_text}\n"
        f"Subtotal     : ₹{booking['subtotal']}\n"
        f"Conv. Fee    : ₹{booking['convenience_fee']}\n"
        f"Discount     : -₹{booking.get('discount', 0)}\n"
        f"Total Paid   : ₹{booking['total_amount']} ({booking.get('payment_method', 'UPI')})\n"
        f"----------------------------------------\n\n"
        f"Please arrive 15 minutes before showtime and present your Movie Magic e-ticket QR pass.\n"
        f"Enjoy the show!"
    )
    return subject, message


def format_booking_cancellation_email(booking: dict[str, Any]) -> tuple[str, str]:
    subject = f"Movie Magic Booking Cancelled — {booking['movie_title']} ({booking['booking_id']})"
    seats_text = ", ".join(booking["seats"])
    message = (
        f"Hello {booking['user_name']},\n\n"
        f"Your booking {booking['booking_id']} for {booking['movie_title']} at "
        f"{booking['theatre_name']}, {booking['city']} ({booking['show_date']} at {booking['show_time']}) "
        f"has been CANCELLED as requested.\n\n"
        f"Released Seats : {seats_text}\n"
        f"Refund Amount  : ₹{booking['total_amount']} (will reflect in 3-5 business days)\n\n"
        f"We hope to see you at the movies again soon!\n"
        f"— Team Movie Magic"
    )
    return subject, message


def format_welcome_email(user: dict[str, Any]) -> tuple[str, str]:
    subject = f"Welcome to Movie Magic, {user['full_name']}!"
    message = (
        f"Hello {user['full_name']},\n\n"
        f"Welcome to Movie Magic — your smart movie ticket booking companion!\n"
        f"Your account ({user['email']}) is now active with preferred city {user.get('city', 'Mumbai')}.\n\n"
        f"Use promo code FIRST100 for ₹100 off your first booking of ₹350 or more.\n"
        f"See you in the front row!\n"
        f"— Team Movie Magic"
    )
    return subject, message


# =============================================================================
# Data Repository Layer: Local JSON Mode vs AWS DynamoDB + SNS Mode
# =============================================================================


class ConflictError(Exception):
    """Raised when seats are already booked or concurrent update fails."""


class NotFoundError(Exception):
    """Raised when a requested entity does not exist."""


class LocalJSONRepository:
    """Thread-safe persistent local JSON store inside instance/demo_data.json."""

    mode = "local"

    def __init__(self, file_path: Path):
        self.file_path = file_path
        self._lock = threading.RLock()
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        with self._lock:
            if not self.file_path.exists():
                self.file_path.parent.mkdir(parents=True, exist_ok=True)
                seed = build_seed_dataset()
                self._write_unsafe(seed)
                logger.info("Initialized local demo database at %s", self.file_path)
            else:
                # Validate JSON integrity
                try:
                    data = self._read_unsafe()
                    for key in ("users", "movies", "shows", "bookings", "notifications"):
                        data.setdefault(key, [])
                    self._write_unsafe(data)
                except Exception as exc:
                    logger.warning("Corrupt local data file (%s). Re-seeding.", exc)
                    self._write_unsafe(build_seed_dataset())

    def _read_unsafe(self) -> dict[str, Any]:
        with self.file_path.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    def _write_unsafe(self, data: dict[str, Any]) -> None:
        tmp_path = self.file_path.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp_path, self.file_path)

    def health_info(self) -> dict[str, Any]:
        return {
            "mode": "local",
            "mode_label": "Local Demo Mode",
            "database": "Persistent JSON (instance/demo_data.json)",
            "notifications": "Local SNS Simulator",
            "aws_region": AWS_REGION,
            "boto3_installed": BOTO3_AVAILABLE,
            "sns_topic_configured": bool(SNS_TOPIC_ARN),
            "tables": {
                "users": USERS_TABLE_NAME,
                "movies": MOVIES_TABLE_NAME,
                "shows": SHOWS_TABLE_NAME,
                "bookings": BOOKINGS_TABLE_NAME,
                "notifications": NOTIFICATIONS_TABLE_NAME,
            },
        }

    # --- Users ---
    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        target = email.strip().lower()
        with self._lock:
            data = self._read_unsafe()
            for u in data["users"]:
                if u.get("email", "").lower() == target:
                    return copy.deepcopy(u)
        return None

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        with self._lock:
            data = self._read_unsafe()
            for u in data["users"]:
                if u.get("user_id") == user_id:
                    return copy.deepcopy(u)
        return None

    def create_user(self, user: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._read_unsafe()
            if any(u.get("email", "").lower() == user["email"].lower() for u in data["users"]):
                raise ConflictError("An account with this email already exists.")
            data["users"].append(user)
            self._write_unsafe(data)
            return copy.deepcopy(user)

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock:
            data = self._read_unsafe()
            return copy.deepcopy(data["users"])

    # --- Movies ---
    def list_movies(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._read_unsafe()["movies"])

    def get_movie(self, movie_id: str) -> dict[str, Any] | None:
        with self._lock:
            for m in self._read_unsafe()["movies"]:
                if m.get("movie_id") == movie_id:
                    return copy.deepcopy(m)
        return None

    def create_movie(self, movie: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._read_unsafe()
            data["movies"].insert(0, movie)
            self._write_unsafe(data)
            return copy.deepcopy(movie)

    def update_movie(self, movie_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._read_unsafe()
            for idx, m in enumerate(data["movies"]):
                if m.get("movie_id") == movie_id:
                    updated = {**m, **updates, "movie_id": movie_id}
                    data["movies"][idx] = updated
                    self._write_unsafe(data)
                    return copy.deepcopy(updated)
        raise NotFoundError("Movie not found.")

    def delete_movie(self, movie_id: str) -> None:
        with self._lock:
            data = self._read_unsafe()
            before = len(data["movies"])
            data["movies"] = [m for m in data["movies"] if m.get("movie_id") != movie_id]
            if len(data["movies"]) == before:
                raise NotFoundError("Movie not found.")
            # Also remove shows belonging to that movie
            data["shows"] = [s for s in data["shows"] if s.get("movie_id") != movie_id]
            self._write_unsafe(data)

    # --- Shows ---
    def list_shows(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._read_unsafe()["shows"])

    def get_show(self, show_id: str) -> dict[str, Any] | None:
        with self._lock:
            for s in self._read_unsafe()["shows"]:
                if s.get("show_id") == show_id:
                    return copy.deepcopy(s)
        return None

    def create_show(self, show: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._read_unsafe()
            data["shows"].append(show)
            self._write_unsafe(data)
            return copy.deepcopy(show)

    def update_show(self, show_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._read_unsafe()
            for idx, s in enumerate(data["shows"]):
                if s.get("show_id") == show_id:
                    updated = {**s, **updates, "show_id": show_id}
                    data["shows"][idx] = updated
                    self._write_unsafe(data)
                    return copy.deepcopy(updated)
        raise NotFoundError("Show not found.")

    def delete_show(self, show_id: str) -> None:
        with self._lock:
            data = self._read_unsafe()
            before = len(data["shows"])
            data["shows"] = [s for s in data["shows"] if s.get("show_id") != show_id]
            if len(data["shows"]) == before:
                raise NotFoundError("Show not found.")
            self._write_unsafe(data)

    # --- Bookings (atomic seat lock under RLock) ---
    def create_booking_atomic(self, show_id: str, seats: list[str], booking: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._read_unsafe()
            show_idx = next((i for i, s in enumerate(data["shows"]) if s["show_id"] == show_id), None)
            if show_idx is None:
                raise NotFoundError("Show not found.")
            show = data["shows"][show_idx]
            booked_set = set(show.get("booked_seats", []))
            conflicts = sorted(set(seats).intersection(booked_set))
            if conflicts:
                raise ConflictError(
                    f"Seats {', '.join(conflicts)} were just booked by another moviegoer. Please pick different seats."
                )
            show["booked_seats"] = sorted(booked_set.union(seats))
            show["version"] = int(show.get("version", 1)) + 1
            data["shows"][show_idx] = show
            data["bookings"].insert(0, booking)
            self._write_unsafe(data)
            return copy.deepcopy(booking)

    def list_bookings(self, user_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            bookings = data_bookings = self._read_unsafe()["bookings"]
            if user_id:
                data_bookings = [b for b in bookings if b.get("user_id") == user_id]
            return copy.deepcopy(
                sorted(data_bookings, key=lambda b: b.get("booking_time", ""), reverse=True)
            )

    def get_booking(self, booking_id: str) -> dict[str, Any] | None:
        with self._lock:
            for b in self._read_unsafe()["bookings"]:
                if b.get("booking_id") == booking_id:
                    return copy.deepcopy(b)
        return None

    def update_booking_sns(self, booking_id: str, sns_status: str, sns_message_id: str) -> None:
        with self._lock:
            data = self._read_unsafe()
            for b in data["bookings"]:
                if b.get("booking_id") == booking_id:
                    b["sns_status"] = sns_status
                    b["sns_message_id"] = sns_message_id
                    self._write_unsafe(data)
                    return

    def cancel_booking_atomic(self, booking_id: str) -> dict[str, Any]:
        with self._lock:
            data = self._read_unsafe()
            b_idx = next((i for i, b in enumerate(data["bookings"]) if b["booking_id"] == booking_id), None)
            if b_idx is None:
                raise NotFoundError("Booking not found.")
            booking = data["bookings"][b_idx]
            if booking.get("status") == "CANCELLED":
                raise ConflictError("Booking is already cancelled.")
            booking["status"] = "CANCELLED"
            booking["cancelled_at"] = now_iso()
            data["bookings"][b_idx] = booking

            # Release seats back to the show
            show_id = booking.get("show_id")
            for s_idx, show in enumerate(data["shows"]):
                if show.get("show_id") == show_id:
                    remaining = set(show.get("booked_seats", [])) - set(booking.get("seats", []))
                    show["booked_seats"] = sorted(remaining)
                    show["version"] = int(show.get("version", 1)) + 1
                    data["shows"][s_idx] = show
                    break

            self._write_unsafe(data)
            return copy.deepcopy(booking)

    # --- SNS Notification Simulation ---
    def publish_notification(
        self,
        event_type: str,
        recipient: str,
        subject: str,
        message: str,
        booking_id: str | None = None,
    ) -> dict[str, Any]:
        msg_id = f"sim-sns-{uuid.uuid4().hex[:10]}"
        record = {
            "notification_id": f"ntf-{uuid.uuid4().hex[:8]}",
            "event_type": event_type,
            "recipient": recipient,
            "subject": subject,
            "message": message,
            "booking_id": booking_id or "",
            "delivery_mode": "SIMULATED_LOCAL_SNS",
            "message_id": msg_id,
            "status": "DELIVERED",
            "timestamp": now_iso(),
        }
        with self._lock:
            data = self._read_unsafe()
            data["notifications"].insert(0, record)
            # Keep last 200 logs tidy
            data["notifications"] = data["notifications"][:200]
            self._write_unsafe(data)
        logger.info("[LOCAL SNS SIMULATED] %s -> %s | Subject: %s | MessageId: %s", event_type, recipient, subject, msg_id)
        return record

    def list_notifications(self, recipient: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            logs = self._read_unsafe()["notifications"]
            if recipient:
                logs = [n for n in logs if n.get("recipient", "").lower() == recipient.lower()]
            return copy.deepcopy(sorted(logs, key=lambda n: n.get("timestamp", ""), reverse=True))


class AWSRepository:
    """
    Production AWS repository using Boto3's default credential chain
    (IAM Role / EC2 Instance Profile). Never uses hardcoded keys.
    """

    mode = "aws"

    def __init__(self) -> None:
        if not BOTO3_AVAILABLE:
            raise RuntimeError("boto3 is not installed.")
        self.dynamodb = boto3.resource("dynamodb", region_name=AWS_REGION)
        self.sns = boto3.client("sns", region_name=AWS_REGION)
        self.users_table = self.dynamodb.Table(USERS_TABLE_NAME)
        self.movies_table = self.dynamodb.Table(MOVIES_TABLE_NAME)
        self.shows_table = self.dynamodb.Table(SHOWS_TABLE_NAME)
        self.bookings_table = self.dynamodb.Table(BOOKINGS_TABLE_NAME)
        self.notifications_table = (
            self.dynamodb.Table(NOTIFICATIONS_TABLE_NAME) if NOTIFICATIONS_TABLE_NAME else None
        )
        # Verify core tables are reachable (uses least-privilege DescribeTable)
        self.movies_table.load()
        logger.info("Connected to AWS DynamoDB (%s) in region %s", MOVIES_TABLE_NAME, AWS_REGION)

    def health_info(self) -> dict[str, Any]:
        return {
            "mode": "aws",
            "mode_label": "AWS Cloud Mode",
            "database": f"Amazon DynamoDB ({AWS_REGION})",
            "notifications": "Amazon SNS" if SNS_TOPIC_ARN else "Amazon SNS (Topic ARN not set)",
            "aws_region": AWS_REGION,
            "boto3_installed": True,
            "sns_topic_configured": bool(SNS_TOPIC_ARN),
            "tables": {
                "users": USERS_TABLE_NAME,
                "movies": MOVIES_TABLE_NAME,
                "shows": SHOWS_TABLE_NAME,
                "bookings": BOOKINGS_TABLE_NAME,
                "notifications": NOTIFICATIONS_TABLE_NAME,
            },
        }

    def _scan_all(self, table: Any, filter_expr: Any = None) -> list[dict[str, Any]]:
        kwargs: dict[str, Any] = {}
        if filter_expr is not None:
            kwargs["FilterExpression"] = filter_expr
        items: list[dict[str, Any]] = []
        resp = table.scan(**kwargs)
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
            resp = table.scan(**kwargs)
            items.extend(resp.get("Items", []))
        return to_python(items)

    # --- Users ---
    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        items = self._scan_all(self.users_table, Attr("email").eq(email.strip().lower()))
        return items[0] if items else None

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        resp = self.users_table.get_item(Key={"user_id": user_id})
        item = resp.get("Item")
        return to_python(item) if item else None

    def create_user(self, user: dict[str, Any]) -> dict[str, Any]:
        if self.get_user_by_email(user["email"]):
            raise ConflictError("An account with this email already exists.")
        self.users_table.put_item(
            Item=to_dynamodb(user),
            ConditionExpression="attribute_not_exists(user_id)",
        )
        return copy.deepcopy(user)

    def list_users(self) -> list[dict[str, Any]]:
        return self._scan_all(self.users_table)

    # --- Movies ---
    def list_movies(self) -> list[dict[str, Any]]:
        return self._scan_all(self.movies_table)

    def get_movie(self, movie_id: str) -> dict[str, Any] | None:
        resp = self.movies_table.get_item(Key={"movie_id": movie_id})
        item = resp.get("Item")
        return to_python(item) if item else None

    def create_movie(self, movie: dict[str, Any]) -> dict[str, Any]:
        self.movies_table.put_item(Item=to_dynamodb(movie))
        return copy.deepcopy(movie)

    def update_movie(self, movie_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        existing = self.get_movie(movie_id)
        if not existing:
            raise NotFoundError("Movie not found.")
        updated = {**existing, **updates, "movie_id": movie_id}
        self.movies_table.put_item(Item=to_dynamodb(updated))
        return copy.deepcopy(updated)

    def delete_movie(self, movie_id: str) -> None:
        if not self.get_movie(movie_id):
            raise NotFoundError("Movie not found.")
        self.movies_table.delete_item(Key={"movie_id": movie_id})
        related_shows = self._scan_all(self.shows_table, Attr("movie_id").eq(movie_id))
        for show in related_shows:
            self.shows_table.delete_item(Key={"show_id": show["show_id"]})

    # --- Shows ---
    def list_shows(self) -> list[dict[str, Any]]:
        return self._scan_all(self.shows_table)

    def get_show(self, show_id: str) -> dict[str, Any] | None:
        resp = self.shows_table.get_item(Key={"show_id": show_id})
        item = resp.get("Item")
        return to_python(item) if item else None

    def create_show(self, show: dict[str, Any]) -> dict[str, Any]:
        self.shows_table.put_item(Item=to_dynamodb(show))
        return copy.deepcopy(show)

    def update_show(self, show_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        existing = self.get_show(show_id)
        if not existing:
            raise NotFoundError("Show not found.")
        updated = {**existing, **updates, "show_id": show_id}
        self.shows_table.put_item(Item=to_dynamodb(updated))
        return copy.deepcopy(updated)

    def delete_show(self, show_id: str) -> None:
        if not self.get_show(show_id):
            raise NotFoundError("Show not found.")
        self.shows_table.delete_item(Key={"show_id": show_id})

    # --- Bookings with Optimistic Concurrency Control on DynamoDB ---
    def create_booking_atomic(self, show_id: str, seats: list[str], booking: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(3):
            show = self.get_show(show_id)
            if not show:
                raise NotFoundError("Show not found.")
            current_booked = set(show.get("booked_seats", []))
            conflicts = sorted(set(seats).intersection(current_booked))
            if conflicts:
                raise ConflictError(
                    f"Seats {', '.join(conflicts)} were just booked by another moviegoer. Please pick different seats."
                )
            expected_version = int(show.get("version", 1))
            new_booked = sorted(current_booked.union(seats))
            try:
                self.shows_table.update_item(
                    Key={"show_id": show_id},
                    UpdateExpression="SET booked_seats = :bs, version = :nv",
                    ConditionExpression="attribute_exists(show_id) AND (attribute_not_exists(version) OR version = :ev)",
                    ExpressionAttributeValues={
                        ":bs": new_booked,
                        ":nv": expected_version + 1,
                        ":ev": expected_version,
                    },
                )
                break
            except ClientError as exc:
                if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    if attempt == 2:
                        raise ConflictError("High booking traffic right now. Please retry seat selection.")
                    continue
                raise

        try:
            self.bookings_table.put_item(Item=to_dynamodb(booking))
        except Exception:
            # Best-effort rollback of seats if booking write fails
            try:
                show_latest = self.get_show(show_id)
                if show_latest:
                    rolled_back = sorted(set(show_latest.get("booked_seats", [])) - set(seats))
                    self.shows_table.update_item(
                        Key={"show_id": show_id},
                        UpdateExpression="SET booked_seats = :bs",
                        ExpressionAttributeValues={":bs": rolled_back},
                    )
            except Exception:
                logger.exception("Seat rollback failed for show %s", show_id)
            raise
        return copy.deepcopy(booking)

    def list_bookings(self, user_id: str | None = None) -> list[dict[str, Any]]:
        if user_id:
            items = self._scan_all(self.bookings_table, Attr("user_id").eq(user_id))
        else:
            items = self._scan_all(self.bookings_table)
        return sorted(items, key=lambda b: b.get("booking_time", ""), reverse=True)

    def get_booking(self, booking_id: str) -> dict[str, Any] | None:
        resp = self.bookings_table.get_item(Key={"booking_id": booking_id})
        item = resp.get("Item")
        return to_python(item) if item else None

    def update_booking_sns(self, booking_id: str, sns_status: str, sns_message_id: str) -> None:
        self.bookings_table.update_item(
            Key={"booking_id": booking_id},
            UpdateExpression="SET sns_status = :s, sns_message_id = :m",
            ExpressionAttributeValues={":s": sns_status, ":m": sns_message_id},
        )

    def cancel_booking_atomic(self, booking_id: str) -> dict[str, Any]:
        booking = self.get_booking(booking_id)
        if not booking:
            raise NotFoundError("Booking not found.")
        if booking.get("status") == "CANCELLED":
            raise ConflictError("Booking is already cancelled.")
        cancelled_at = now_iso()
        self.bookings_table.update_item(
            Key={"booking_id": booking_id},
            UpdateExpression="SET #st = :st, cancelled_at = :ca",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={":st": "CANCELLED", ":ca": cancelled_at},
        )
        show = self.get_show(booking["show_id"])
        if show:
            remaining = sorted(set(show.get("booked_seats", [])) - set(booking.get("seats", [])))
            self.shows_table.update_item(
                Key={"show_id": booking["show_id"]},
                UpdateExpression="SET booked_seats = :bs, version = :nv",
                ExpressionAttributeValues={
                    ":bs": remaining,
                    ":nv": int(show.get("version", 1)) + 1,
                },
            )
        booking["status"] = "CANCELLED"
        booking["cancelled_at"] = cancelled_at
        return booking

    # --- Amazon SNS ---
    def publish_notification(
        self,
        event_type: str,
        recipient: str,
        subject: str,
        message: str,
        booking_id: str | None = None,
    ) -> dict[str, Any]:
        msg_id = ""
        status = "FAILED"
        delivery_mode = "AWS_SNS"
        if SNS_TOPIC_ARN:
            try:
                resp = self.sns.publish(
                    TopicArn=SNS_TOPIC_ARN,
                    Subject=subject[:100],
                    Message=message,
                    MessageAttributes={
                        "event_type": {"DataType": "String", "StringValue": event_type},
                        "recipient": {"DataType": "String", "StringValue": recipient},
                    },
                )
                msg_id = resp.get("MessageId", "")
                status = "DELIVERED"
            except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                logger.error("Amazon SNS publish failed: %s", exc)
                status = f"ERROR: {type(exc).__name__}"
        else:
            status = "SKIPPED_NO_TOPIC_ARN"
            delivery_mode = "AWS_SNS_UNCONFIGURED"
            logger.warning("SNS_TOPIC_ARN is not configured; skipping SNS publish for %s", event_type)

        record = {
            "notification_id": f"ntf-{uuid.uuid4().hex[:8]}",
            "event_type": event_type,
            "recipient": recipient,
            "subject": subject,
            "message": message,
            "booking_id": booking_id or "",
            "delivery_mode": delivery_mode,
            "message_id": msg_id,
            "status": status,
            "timestamp": now_iso(),
        }
        if self.notifications_table is not None:
            try:
                self.notifications_table.put_item(Item=to_dynamodb(record))
            except Exception as exc:
                logger.warning("Optional notifications table write skipped: %s", exc)
        return record

    def list_notifications(self, recipient: str | None = None) -> list[dict[str, Any]]:
        if self.notifications_table is None:
            return []
        try:
            if recipient:
                items = self._scan_all(self.notifications_table, Attr("recipient").eq(recipient.lower()))
            else:
                items = self._scan_all(self.notifications_table)
            return sorted(items, key=lambda n: n.get("timestamp", ""), reverse=True)
        except Exception as exc:
            logger.warning("Unable to read notifications table: %s", exc)
            return []

    def seed_if_empty(self) -> None:
        if self.list_movies():
            logger.info("AWS DynamoDB already contains movies; skipping seed.")
            return
        seed = build_seed_dataset()
        for user in seed["users"]:
            self.users_table.put_item(Item=to_dynamodb(user))
        for movie in seed["movies"]:
            self.movies_table.put_item(Item=to_dynamodb(movie))
        for show in seed["shows"]:
            self.shows_table.put_item(Item=to_dynamodb(show))
        for booking in seed["bookings"]:
            self.bookings_table.put_item(Item=to_dynamodb(booking))
        if self.notifications_table is not None:
            for ntf in seed["notifications"]:
                try:
                    self.notifications_table.put_item(Item=to_dynamodb(ntf))
                except Exception:
                    pass
        logger.info("Seeded AWS DynamoDB tables with Movie Magic initial catalog.")


def create_repository() -> LocalJSONRepository | AWSRepository:
    want_aws = APP_MODE_CONFIG == "aws" or (APP_MODE_CONFIG == "auto" and USE_AWS_FLAG)
    if want_aws:
        try:
            return AWSRepository()
        except (NoCredentialsError, ClientError, EndpointConnectionError, BotoCoreError, RuntimeError) as exc:
            if APP_MODE_CONFIG == "aws":
                logger.error("APP_MODE=aws failed (%s). Falling back to local demo mode.", exc)
            else:
                logger.info("AWS not reachable (%s). Starting in Local Demo Mode.", exc)
    return LocalJSONRepository(LOCAL_DATA_FILE)


# =============================================================================
# Flask Application Initialization
# =============================================================================

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY") or f"movie-magic-local-{secrets.token_hex(16)}"
app.config["JSON_SORT_KEYS"] = False
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

repo = create_repository()


def sanitize_user(user: dict[str, Any] | None) -> dict[str, Any] | None:
    if not user:
        return None
    return {
        "user_id": user["user_id"],
        "full_name": user["full_name"],
        "email": user["email"],
        "phone": user.get("phone", ""),
        "city": user.get("city", "Mumbai"),
        "role": user.get("role", "customer"),
        "created_at": user.get("created_at", ""),
    }


def current_user() -> dict[str, Any] | None:
    uid = session.get("user_id")
    if not uid:
        return None
    return sanitize_user(repo.get_user_by_id(uid))


def login_required_api(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            return jsonify({"error": "Please sign in to continue.", "auth_required": True}), 401
        return fn(*args, **kwargs)

    return wrapper


def admin_required_api(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            return jsonify({"error": "Authentication required.", "auth_required": True}), 401
        if user.get("role") != "admin":
            return jsonify({"error": "Admin access required."}), 403
        return fn(*args, **kwargs)

    return wrapper


@app.context_processor
def inject_globals() -> dict[str, Any]:
    return {
        "app_user": current_user(),
        "app_health": repo.health_info(),
        "cities": CITIES,
        "selected_city": session.get("selected_city", "Mumbai"),
        "current_year": dt.date.today().year,
    }


# =============================================================================
# Error Handlers
# =============================================================================


@app.errorhandler(404)
def handle_404(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Resource not found."}), 404
    return render_template("index.html", error_banner="The requested page could not be found."), 404


@app.errorhandler(500)
def handle_500(err):
    logger.exception("Unhandled server error: %s", err)
    if request.path.startswith("/api/"):
        return jsonify({"error": "An internal server error occurred."}), 500
    return render_template("index.html", error_banner="Something went wrong on our side."), 500


# =============================================================================
# Frontend Page Routes
# =============================================================================


@app.route("/")
def index():
    movies = repo.list_movies()
    now_showing = [m for m in movies if m.get("status") == "now_showing"]
    coming_soon = [m for m in movies if m.get("status") == "coming_soon"]
    featured = [m for m in now_showing if m.get("featured")] or now_showing[:3]
    genres = sorted({g for m in movies for g in m.get("genre", [])})
    return render_template(
        "index.html",
        featured_movies=featured,
        now_showing=now_showing,
        coming_soon=coming_soon,
        genres=genres,
        theatres=THEATRES,
        promo_codes=list(PROMO_CODES.values()),
    )


@app.route("/movies")
def movies_page():
    movies = repo.list_movies()
    genres = sorted({g for m in movies for g in m.get("genre", [])})
    languages = sorted({l for m in movies for l in m.get("language", [])})
    formats = sorted({f for m in movies for f in m.get("formats", [])})
    return render_template(
        "movies.html",
        movies=movies,
        genres=genres,
        languages=languages,
        formats=formats,
        initial_query=request.args.get("q", ""),
        initial_genre=request.args.get("genre", ""),
        initial_city=request.args.get("city", session.get("selected_city", "Mumbai")),
    )


@app.route("/movie/<movie_id>")
def movie_detail_page(movie_id: str):
    movie = repo.get_movie(movie_id)
    if not movie:
        abort(404)
    today = dt.date.today()
    dates = []
    for i in range(4):
        d = today + dt.timedelta(days=i)
        dates.append(
            {
                "iso": d.isoformat(),
                "day_label": "Today" if i == 0 else ("Tomorrow" if i == 1 else d.strftime("%a")),
                "date_num": d.strftime("%d %b"),
            }
        )
    return render_template(
        "movie_detail.html",
        movie=movie,
        dates=dates,
        selected_date=request.args.get("date", dates[0]["iso"]),
    )


@app.route("/show/<show_id>/seats")
def seat_selection_page(show_id: str):
    show = repo.get_show(show_id)
    if not show:
        abort(404)
    movie = repo.get_movie(show["movie_id"])
    if not movie:
        abort(404)
    return render_template(
        "seat_selection.html",
        show=show,
        movie=movie,
        seat_rows=SEAT_ROWS,
        seats_per_row=SEATS_PER_ROW,
        max_seats=MAX_SEATS_PER_BOOKING,
        convenience_fee_per_seat=CONVENIENCE_FEE_PER_SEAT,
        promo_codes=list(PROMO_CODES.values()),
    )


@app.route("/booking/<booking_id>")
def booking_confirmation_page(booking_id: str):
    booking = repo.get_booking(booking_id)
    if not booking:
        abort(404)
    user = current_user()
    if user and booking.get("user_id") != user["user_id"] and user.get("role") != "admin":
        abort(404)
    # Find matching SNS notification log
    notifications = repo.list_notifications()
    booking_ntfs = [n for n in notifications if n.get("booking_id") == booking_id]
    return render_template(
        "booking_confirmation.html",
        booking=booking,
        notifications=booking_ntfs,
    )


@app.route("/my-bookings")
def my_bookings_page():
    user = current_user()
    if not user:
        return redirect(url_for("login_page", next=url_for("my_bookings_page")))
    bookings = repo.list_bookings(user_id=user["user_id"])
    return render_template("my_bookings.html", bookings=bookings)


@app.route("/login")
def login_page():
    if current_user():
        return redirect(url_for("index"))
    return render_template("auth.html", auth_mode="login", next_url=request.args.get("next", "/"))


@app.route("/register")
def register_page():
    if current_user():
        return redirect(url_for("index"))
    return render_template("auth.html", auth_mode="register", next_url=request.args.get("next", "/"))


@app.route("/logout")
def logout_route():
    session.pop("user_id", None)
    return redirect(url_for("index"))


@app.route("/admin")
def admin_page():
    user = current_user()
    if not user:
        return redirect(url_for("login_page", next=url_for("admin_page")))
    if user.get("role") != "admin":
        return render_template(
            "auth.html",
            auth_mode="login",
            next_url="/admin",
            access_error="Please sign in with an Admin account to access the Movie Magic Command Center.",
        )
    return render_template("admin.html", theatres=THEATRES)


# =============================================================================
# REST API Endpoints
# =============================================================================


@app.route("/api/status", methods=["GET"])
def api_status():
    return jsonify({"status": "ok", **repo.health_info()})


@app.route("/api/cities", methods=["GET"])
def api_cities():
    return jsonify({"cities": CITIES, "selected_city": session.get("selected_city", "Mumbai")})


@app.route("/api/city", methods=["POST"])
def api_set_city():
    payload = request.get_json(silent=True) or {}
    city = clean_str(payload.get("city"), 60)
    if city not in CITIES:
        return jsonify({"error": "Unsupported city selected."}), 400
    session["selected_city"] = city
    return jsonify({"selected_city": city})


# --- Authentication APIs ---


@app.route("/api/auth/register", methods=["POST"])
def api_register():
    payload = request.get_json(silent=True) or {}
    full_name = clean_str(payload.get("full_name"), 100)
    email = clean_str(payload.get("email"), 120).lower()
    phone = clean_str(payload.get("phone"), 30)
    city = clean_str(payload.get("city"), 60) or "Mumbai"
    password = str(payload.get("password") or "")

    if len(full_name) < 2:
        return jsonify({"error": "Please enter your full name (at least 2 characters)."}), 400
    if not is_valid_email(email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters long."}), 400
    if city not in CITIES:
        city = "Mumbai"

    user = {
        "user_id": f"usr-{uuid.uuid4().hex[:10]}",
        "full_name": full_name,
        "email": email,
        "phone": phone,
        "city": city,
        "password_hash": generate_password_hash(password),
        "role": "customer",
        "created_at": now_iso(),
    }
    try:
        repo.create_user(user)
    except ConflictError as exc:
        return jsonify({"error": str(exc)}), 409
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        logger.error("AWS error on register: %s", exc)
        return jsonify({"error": "Cloud database error while creating account."}), 502

    session["user_id"] = user["user_id"]
    session["selected_city"] = city

    subj, msg = format_welcome_email(user)
    ntf = repo.publish_notification("USER_REGISTERED", email, subj, msg)

    return (
        jsonify(
            {
                "message": "Account created successfully! Welcome email dispatched.",
                "user": sanitize_user(user),
                "notification": ntf,
            }
        ),
        201,
    )


@app.route("/api/auth/login", methods=["POST"])
def api_login():
    payload = request.get_json(silent=True) or {}
    email = clean_str(payload.get("email"), 120).lower()
    password = str(payload.get("password") or "")

    if not email or not password:
        return jsonify({"error": "Email and password are required."}), 400

    try:
        user = repo.get_user_by_email(email)
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        logger.error("AWS error on login: %s", exc)
        return jsonify({"error": "Cloud database error while signing in."}), 502

    if not user or not check_password_hash(user.get("password_hash", ""), password):
        return jsonify({"error": "Invalid email or password."}), 401

    session["user_id"] = user["user_id"]
    session["selected_city"] = user.get("city", "Mumbai")
    return jsonify({"message": f"Welcome back, {user['full_name']}!", "user": sanitize_user(user)})


@app.route("/api/auth/logout", methods=["POST"])
def api_logout():
    session.pop("user_id", None)
    return jsonify({"message": "Signed out successfully."})


@app.route("/api/auth/me", methods=["GET"])
def api_me():
    user = current_user()
    if not user:
        return jsonify({"authenticated": False, "user": None})
    return jsonify({"authenticated": True, "user": user})


# --- Movies APIs (CRUD) ---


@app.route("/api/movies", methods=["GET"])
def api_list_movies():
    q = clean_str(request.args.get("q"), 100).lower()
    genre = clean_str(request.args.get("genre"), 50).lower()
    language = clean_str(request.args.get("language"), 50).lower()
    fmt = clean_str(request.args.get("format"), 50).lower()
    status = clean_str(request.args.get("status"), 30).lower()
    sort_by = clean_str(request.args.get("sort"), 30).lower()

    movies = repo.list_movies()
    if q:
        movies = [
            m
            for m in movies
            if q in m.get("title", "").lower()
            or q in " ".join(m.get("genre", [])).lower()
            or q in " ".join(m.get("cast", [])).lower()
            or q in m.get("director", "").lower()
            or q in m.get("synopsis", "").lower()
        ]
    if genre:
        movies = [m for m in movies if genre in [g.lower() for g in m.get("genre", [])]]
    if language:
        movies = [m for m in movies if language in [l.lower() for l in m.get("language", [])]]
    if fmt:
        movies = [m for m in movies if fmt in [f.lower() for f in m.get("formats", [])]]
    if status:
        movies = [m for m in movies if m.get("status", "").lower() == status]

    if sort_by == "rating":
        movies.sort(key=lambda m: float(m.get("rating", 0)), reverse=True)
    elif sort_by == "release":
        movies.sort(key=lambda m: m.get("release_date", ""), reverse=True)
    elif sort_by == "price":
        movies.sort(key=lambda m: float(m.get("base_price", 0)))

    return jsonify({"movies": movies, "count": len(movies)})


@app.route("/api/movies/<movie_id>", methods=["GET"])
def api_get_movie(movie_id: str):
    movie = repo.get_movie(movie_id)
    if not movie:
        return jsonify({"error": "Movie not found."}), 404
    return jsonify({"movie": movie})


@app.route("/api/movies", methods=["POST"])
@admin_required_api
def api_create_movie():
    payload = request.get_json(silent=True) or {}
    title = clean_str(payload.get("title"), 120)
    if not title:
        return jsonify({"error": "Movie title is required."}), 400

    def split_list(val: Any, default: list[str]) -> list[str]:
        if isinstance(val, list):
            return [clean_str(x, 60) for x in val if clean_str(x, 60)] or default
        parts = [p.strip() for p in str(val or "").split(",") if p.strip()]
        return parts or default

    movie = {
        "movie_id": f"mov-{uuid.uuid4().hex[:6]}",
        "title": title,
        "tagline": clean_str(payload.get("tagline"), 180) or "Experience it on the big screen.",
        "genre": split_list(payload.get("genre"), ["Drama"]),
        "language": split_list(payload.get("language"), ["English"]),
        "formats": split_list(payload.get("formats"), ["2D"]),
        "duration_mins": max(40, int(payload.get("duration_mins") or 120)),
        "rating": round(min(10.0, max(1.0, float(payload.get("rating") or 8.2))), 1),
        "votes": clean_str(payload.get("votes"), 20) or "1.2K",
        "certificate": clean_str(payload.get("certificate"), 10) or "UA",
        "release_date": clean_str(payload.get("release_date"), 20) or dt.date.today().isoformat(),
        "status": "coming_soon" if payload.get("status") == "coming_soon" else "now_showing",
        "poster_url": clean_str(payload.get("poster_url"), 300) or "/static/images/astral_horizon.png",
        "director": clean_str(payload.get("director"), 100) or "TBA",
        "cast": split_list(payload.get("cast"), ["Ensemble Cast"]),
        "synopsis": clean_str(payload.get("synopsis"), 800) or "A thrilling new theatrical release.",
        "base_price": max(100, int(payload.get("base_price") or 200)),
        "featured": bool(payload.get("featured", False)),
    }
    try:
        created = repo.create_movie(movie)
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        logger.error("AWS error creating movie: %s", exc)
        return jsonify({"error": "Failed to save movie to cloud database."}), 502
    return jsonify({"message": "Movie added successfully.", "movie": created}), 201


@app.route("/api/movies/<movie_id>", methods=["PUT"])
@admin_required_api
def api_update_movie(movie_id: str):
    payload = request.get_json(silent=True) or {}
    allowed_fields = {
        "title",
        "tagline",
        "genre",
        "language",
        "formats",
        "duration_mins",
        "rating",
        "certificate",
        "release_date",
        "status",
        "poster_url",
        "director",
        "cast",
        "synopsis",
        "base_price",
        "featured",
    }
    updates: dict[str, Any] = {}
    for k in allowed_fields:
        if k in payload:
            val = payload[k]
            if k in ("genre", "language", "formats", "cast") and isinstance(val, str):
                updates[k] = [p.strip() for p in val.split(",") if p.strip()]
            elif k in ("duration_mins", "base_price"):
                updates[k] = int(val)
            elif k == "rating":
                updates[k] = round(float(val), 1)
            else:
                updates[k] = val
    try:
        updated = repo.update_movie(movie_id, updates)
    except NotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        logger.error("AWS error updating movie: %s", exc)
        return jsonify({"error": "Failed to update movie."}), 502
    return jsonify({"message": "Movie updated successfully.", "movie": updated})


@app.route("/api/movies/<movie_id>", methods=["DELETE"])
@admin_required_api
def api_delete_movie(movie_id: str):
    try:
        repo.delete_movie(movie_id)
    except NotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        logger.error("AWS error deleting movie: %s", exc)
        return jsonify({"error": "Failed to delete movie."}), 502
    return jsonify({"message": "Movie and its scheduled shows removed."})


# --- Theatres & Shows APIs (CRUD) ---


@app.route("/api/theatres", methods=["GET"])
def api_theatres():
    city = clean_str(request.args.get("city"), 60).lower()
    items = [t for t in THEATRES if not city or t["city"].lower() == city]
    return jsonify({"theatres": items})


@app.route("/api/shows", methods=["GET"])
def api_list_shows():
    movie_id = clean_str(request.args.get("movie_id"), 60)
    city = clean_str(request.args.get("city"), 60).lower()
    show_date = clean_str(request.args.get("date"), 20)
    theatre_id = clean_str(request.args.get("theatre_id"), 60)

    shows = repo.list_shows()
    movies_map = {m["movie_id"]: m["title"] for m in repo.list_movies()}

    filtered = []
    for s in shows:
        if movie_id and s.get("movie_id") != movie_id:
            continue
        if city and s.get("city", "").lower() != city:
            continue
        if show_date and s.get("show_date") != show_date:
            continue
        if theatre_id and s.get("theatre_id") != theatre_id:
            continue
        enriched = {**s, **compute_show_availability(s), "movie_title": movies_map.get(s.get("movie_id"), "Unknown")}
        filtered.append(enriched)

    filtered.sort(key=lambda s: (s.get("show_date", ""), s.get("theatre_name", ""), s.get("show_time", "")))
    return jsonify({"shows": filtered, "count": len(filtered)})


@app.route("/api/shows/<show_id>", methods=["GET"])
def api_get_show(show_id: str):
    show = repo.get_show(show_id)
    if not show:
        return jsonify({"error": "Show not found."}), 404
    movie = repo.get_movie(show["movie_id"])
    return jsonify({"show": {**show, **compute_show_availability(show)}, "movie": movie})


@app.route("/api/shows/<show_id>/seats", methods=["GET"])
def api_get_show_seats(show_id: str):
    show = repo.get_show(show_id)
    if not show:
        return jsonify({"error": "Show not found."}), 404
    booked = set(show.get("booked_seats", []))
    prices = show.get("seat_prices", {"regular": 180, "executive": 280, "vip": 420})
    layout = []
    for row_info in SEAT_ROWS:
        seats = []
        for num in range(1, SEATS_PER_ROW + 1):
            code = f"{row_info['row']}{num}"
            seats.append(
                {
                    "code": code,
                    "row": row_info["row"],
                    "number": num,
                    "tier": row_info["tier"],
                    "tier_label": row_info["label"],
                    "price": int(prices.get(row_info["tier"], 200)),
                    "booked": code in booked,
                }
            )
        layout.append({**row_info, "price": int(prices.get(row_info["tier"], 200)), "seats": seats})
    return jsonify(
        {
            "show_id": show_id,
            "layout": layout,
            "booked_seats": sorted(booked),
            "availability": compute_show_availability(show),
        }
    )


@app.route("/api/shows", methods=["POST"])
@admin_required_api
def api_create_show():
    payload = request.get_json(silent=True) or {}
    movie_id = clean_str(payload.get("movie_id"), 60)
    theatre_id = clean_str(payload.get("theatre_id"), 60)
    show_date = clean_str(payload.get("show_date"), 20)
    show_time = clean_str(payload.get("show_time"), 20)

    movie = repo.get_movie(movie_id)
    if not movie:
        return jsonify({"error": "Selected movie does not exist."}), 400
    theatre = next((t for t in THEATRES if t["theatre_id"] == theatre_id), None)
    if not theatre:
        return jsonify({"error": "Selected theatre does not exist."}), 400
    if not show_date or not show_time:
        return jsonify({"error": "Show date and show time are required."}), 400

    regular = max(100, int(payload.get("regular_price") or 180))
    executive = max(regular, int(payload.get("executive_price") or 280))
    vip = max(executive, int(payload.get("vip_price") or 420))

    show = {
        "show_id": f"shw-{uuid.uuid4().hex[:6]}",
        "movie_id": movie_id,
        "theatre_id": theatre_id,
        "theatre_name": theatre["name"],
        "city": theatre["city"],
        "theatre_address": theatre["address"],
        "screen_name": clean_str(payload.get("screen_name"), 40) or "Screen 1",
        "show_date": show_date,
        "show_time": show_time,
        "format": clean_str(payload.get("format"), 30) or "2D",
        "language": clean_str(payload.get("language"), 30) or movie["language"][0],
        "total_seats": TOTAL_SEATS_DEFAULT,
        "booked_seats": [],
        "seat_prices": {"regular": regular, "executive": executive, "vip": vip},
        "status": "ACTIVE",
        "version": 1,
    }
    created = repo.create_show(show)
    return jsonify({"message": "Show scheduled successfully.", "show": created}), 201


@app.route("/api/shows/<show_id>", methods=["PUT"])
@admin_required_api
def api_update_show(show_id: str):
    payload = request.get_json(silent=True) or {}
    updates: dict[str, Any] = {}
    for field in ("show_date", "show_time", "screen_name", "format", "language", "status"):
        if field in payload:
            updates[field] = clean_str(payload[field], 40)
    if any(k in payload for k in ("regular_price", "executive_price", "vip_price")):
        existing = repo.get_show(show_id)
        if not existing:
            return jsonify({"error": "Show not found."}), 404
        prices = dict(existing.get("seat_prices", {}))
        if "regular_price" in payload:
            prices["regular"] = max(100, int(payload["regular_price"]))
        if "executive_price" in payload:
            prices["executive"] = max(100, int(payload["executive_price"]))
        if "vip_price" in payload:
            prices["vip"] = max(100, int(payload["vip_price"]))
        updates["seat_prices"] = prices
    try:
        updated = repo.update_show(show_id, updates)
    except NotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    return jsonify({"message": "Show updated successfully.", "show": updated})


@app.route("/api/shows/<show_id>", methods=["DELETE"])
@admin_required_api
def api_delete_show(show_id: str):
    try:
        repo.delete_show(show_id)
    except NotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    return jsonify({"message": "Show removed successfully."})


# --- Promo Validation ---


@app.route("/api/promos/validate", methods=["POST"])
def api_validate_promo():
    payload = request.get_json(silent=True) or {}
    code = clean_str(payload.get("code"), 30)
    subtotal = float(payload.get("subtotal") or 0)
    seat_count = int(payload.get("seat_count") or 0)
    result = evaluate_promo(code, subtotal, seat_count)
    return jsonify(result), (200 if result["valid"] else 400)


# --- Bookings APIs (CRUD + Atomic Seat Lock + SNS Dispatch) ---


@app.route("/api/bookings", methods=["GET"])
@login_required_api
def api_list_bookings():
    user = current_user()
    if user["role"] == "admin" and request.args.get("scope") == "all":
        bookings = repo.list_bookings()
    else:
        bookings = repo.list_bookings(user_id=user["user_id"])
    return jsonify({"bookings": bookings, "count": len(bookings)})


@app.route("/api/bookings/<booking_id>", methods=["GET"])
@login_required_api
def api_get_booking(booking_id: str):
    booking = repo.get_booking(booking_id)
    if not booking:
        return jsonify({"error": "Booking not found."}), 404
    user = current_user()
    if booking.get("user_id") != user["user_id"] and user.get("role") != "admin":
        return jsonify({"error": "Unauthorized to view this booking."}), 403
    return jsonify({"booking": booking})


@app.route("/api/bookings", methods=["POST"])
def api_create_booking():
    user = current_user()
    payload = request.get_json(silent=True) or {}

    show_id = clean_str(payload.get("show_id"), 60)
    raw_seats = payload.get("seats") or []
    seats = sorted({clean_str(s, 5).upper() for s in raw_seats if clean_str(s, 5)})
    promo_code = clean_str(payload.get("promo_code"), 30).upper()
    payment_method = clean_str(payload.get("payment_method"), 40) or "UPI"

    # Allow logged-in users OR guest email checkout for smooth UX
    contact_name = clean_str(payload.get("customer_name") or (user["full_name"] if user else ""), 100)
    contact_email = clean_str(payload.get("customer_email") or (user["email"] if user else ""), 120).lower()
    contact_phone = clean_str(payload.get("customer_phone") or (user["phone"] if user else ""), 30)

    if not user:
        return jsonify({"error": "Please sign in to complete your booking.", "auth_required": True}), 401

    if not show_id:
        return jsonify({"error": "Show ID is required."}), 400
    if not seats:
        return jsonify({"error": "Please select at least one seat."}), 400
    if len(seats) > MAX_SEATS_PER_BOOKING:
        return jsonify({"error": f"You can book at most {MAX_SEATS_PER_BOOKING} seats per transaction."}), 400
    if not is_valid_email(contact_email):
        return jsonify({"error": "Please provide a valid email address for booking confirmation."}), 400

    show = repo.get_show(show_id)
    if not show:
        return jsonify({"error": "Selected show could not be found."}), 404
    movie = repo.get_movie(show["movie_id"])
    if not movie:
        return jsonify({"error": "Movie details could not be found."}), 404

    prices = show.get("seat_prices", {"regular": 180, "executive": 280, "vip": 420})
    seat_details = []
    subtotal = 0
    for code in seats:
        row_info = seat_tier_for_code(code)
        if not row_info:
            return jsonify({"error": f"Invalid seat code: {code}"}), 400
        price = int(prices.get(row_info["tier"], 200))
        subtotal += price
        seat_details.append({"seat": code, "tier": row_info["label"], "price": price})

    convenience_fee = CONVENIENCE_FEE_PER_SEAT * len(seats)
    discount = 0
    applied_promo = ""
    if promo_code:
        promo_result = evaluate_promo(promo_code, subtotal, len(seats))
        if not promo_result["valid"]:
            return jsonify({"error": promo_result["message"]}), 400
        discount = int(promo_result["discount"])
        applied_promo = promo_result["code"]

    total_amount = max(0, subtotal + convenience_fee - discount)
    booking_id = f"MM-{dt.date.today().strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"

    booking = {
        "booking_id": booking_id,
        "user_id": user["user_id"],
        "user_name": contact_name or user["full_name"],
        "user_email": contact_email,
        "user_phone": contact_phone,
        "show_id": show_id,
        "movie_id": movie["movie_id"],
        "movie_title": movie["title"],
        "poster_url": movie.get("poster_url", ""),
        "theatre_name": show["theatre_name"],
        "city": show["city"],
        "screen_name": show["screen_name"],
        "show_date": show["show_date"],
        "show_time": show["show_time"],
        "format": show["format"],
        "language": show.get("language", "English"),
        "seats": seats,
        "seat_details": seat_details,
        "subtotal": subtotal,
        "convenience_fee": convenience_fee,
        "discount": discount,
        "promo_code": applied_promo,
        "total_amount": total_amount,
        "payment_method": payment_method,
        "status": "CONFIRMED",
        "booking_time": now_iso(),
        "sns_status": "PENDING",
        "sns_message_id": "",
    }

    try:
        repo.create_booking_atomic(show_id, seats, booking)
    except ConflictError as exc:
        return jsonify({"error": str(exc)}), 409
    except NotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        logger.error("AWS error during booking creation: %s", exc)
        return jsonify({"error": "Database error while locking seats. Please try again."}), 502

    # Send confirmation email through SNS (or local simulator)
    subj, msg = format_booking_confirmation_email(booking)
    ntf = repo.publish_notification("BOOKING_CONFIRMED", contact_email, subj, msg, booking_id=booking_id)
    sns_status = "SIMULATED" if repo.mode == "local" else ntf.get("status", "UNKNOWN")
    repo.update_booking_sns(booking_id, sns_status, ntf.get("message_id", ""))
    booking["sns_status"] = sns_status
    booking["sns_message_id"] = ntf.get("message_id", "")

    return (
        jsonify(
            {
                "message": "Booking confirmed! Confirmation email dispatched.",
                "booking": booking,
                "notification": ntf,
                "redirect_url": url_for("booking_confirmation_page", booking_id=booking_id),
            }
        ),
        201,
    )


@app.route("/api/bookings/<booking_id>/cancel", methods=["POST"])
@app.route("/api/bookings/<booking_id>", methods=["DELETE"])
@login_required_api
def api_cancel_booking(booking_id: str):
    user = current_user()
    existing = repo.get_booking(booking_id)
    if not existing:
        return jsonify({"error": "Booking not found."}), 404
    if existing.get("user_id") != user["user_id"] and user.get("role") != "admin":
        return jsonify({"error": "Unauthorized to cancel this booking."}), 403

    try:
        cancelled = repo.cancel_booking_atomic(booking_id)
    except ConflictError as exc:
        return jsonify({"error": str(exc)}), 409
    except NotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        logger.error("AWS error cancelling booking: %s", exc)
        return jsonify({"error": "Cloud database error while cancelling booking."}), 502

    subj, msg = format_booking_cancellation_email(cancelled)
    ntf = repo.publish_notification(
        "BOOKING_CANCELLED",
        cancelled["user_email"],
        subj,
        msg,
        booking_id=booking_id,
    )
    return jsonify(
        {
            "message": f"Booking {booking_id} cancelled and seats released.",
            "booking": cancelled,
            "notification": ntf,
        }
    )


# --- Notifications & Admin Stats ---


@app.route("/api/notifications", methods=["GET"])
@login_required_api
def api_notifications():
    user = current_user()
    if user.get("role") == "admin" and request.args.get("scope") == "all":
        logs = repo.list_notifications()
    else:
        logs = repo.list_notifications(recipient=user["email"])
    return jsonify({"notifications": logs, "count": len(logs)})


@app.route("/api/admin/stats", methods=["GET"])
@admin_required_api
def api_admin_stats():
    movies = repo.list_movies()
    shows = repo.list_shows()
    bookings = repo.list_bookings()
    users = repo.list_users()
    notifications = repo.list_notifications()

    confirmed = [b for b in bookings if b.get("status") == "CONFIRMED"]
    cancelled = [b for b in bookings if b.get("status") == "CANCELLED"]
    total_revenue = sum(float(b.get("total_amount", 0)) for b in confirmed)
    tickets_sold = sum(len(b.get("seats", [])) for b in confirmed)

    total_capacity = sum(int(s.get("total_seats", TOTAL_SEATS_DEFAULT)) for s in shows)
    total_occupied = sum(len(s.get("booked_seats", [])) for s in shows)
    avg_occupancy = round((total_occupied / total_capacity) * 100, 1) if total_capacity else 0.0

    # Revenue by movie
    movie_rev: dict[str, dict[str, Any]] = {}
    for b in confirmed:
        title = b.get("movie_title", "Unknown")
        entry = movie_rev.setdefault(title, {"title": title, "revenue": 0, "tickets": 0, "bookings": 0})
        entry["revenue"] += float(b.get("total_amount", 0))
        entry["tickets"] += len(b.get("seats", []))
        entry["bookings"] += 1

    top_movies = sorted(movie_rev.values(), key=lambda x: x["revenue"], reverse=True)

    return jsonify(
        {
            "stats": {
                "total_revenue": int(total_revenue),
                "tickets_sold": tickets_sold,
                "confirmed_bookings": len(confirmed),
                "cancelled_bookings": len(cancelled),
                "total_movies": len(movies),
                "now_showing": len([m for m in movies if m.get("status") == "now_showing"]),
                "total_shows": len(shows),
                "total_users": len(users),
                "avg_occupancy_pct": avg_occupancy,
                "notifications_sent": len(notifications),
            },
            "top_movies": top_movies,
            "system": repo.health_info(),
        }
    )


# =============================================================================
# CLI Entry Point
# =============================================================================

if __name__ == "__main__":
    if "--seed-aws" in sys.argv:
        if isinstance(repo, AWSRepository):
            repo.seed_if_empty()
            print("AWS DynamoDB seeding check complete.")
        else:
            print("ERROR: Not connected to AWS mode. Set APP_MODE=aws and configure IAM credentials.")
            sys.exit(1)
        sys.exit(0)

    port = int(os.getenv("PORT", "5000"))
    host = os.getenv("HOST", "127.0.0.1")
    debug = os.getenv("FLASK_DEBUG", "false").lower() in ("1", "true", "yes")
    logger.info("Starting Movie Magic on http://%s:%d [%s]", host, port, repo.health_info()["mode_label"])
    app.run(host=host, port=port, debug=debug)
