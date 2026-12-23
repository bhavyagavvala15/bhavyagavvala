"""
Movie Magic: Smart Movie Ticket Booking System
Single-file Flask backend integrating Boto3 (Amazon DynamoDB + Amazon SNS)
with IAM role-based authentication and a persistent Local Demo Mode fallback.
"""

from __future__ import annotations

import copy
import datetime as dt
import decimal
import json
import logging
import os
import re
import secrets
import threading
import uuid
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv
from flask import (
    Flask,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import boto3
    from botocore.config import Config as BotoConfig
    from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

    BOTO3_AVAILABLE = True
except ImportError:  # pragma: no cover
    boto3 = None
    BotoConfig = None
    BotoCoreError = Exception
    ClientError = Exception
    NoCredentialsError = Exception
    BOTO3_AVAILABLE = False

# ---------------------------------------------------------------------------
# Configuration (non-secret environment variables only; never hardcode keys)
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

INSTANCE_DIR = BASE_DIR / "instance"
INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
LOCAL_DATA_PATH = Path(
    os.getenv("LOCAL_DATA_PATH", str(INSTANCE_DIR / "demo_data.json"))
)

APP_MODE_REQUESTED = os.getenv("APP_MODE", "auto").strip().lower()
AWS_REGION = os.getenv("AWS_REGION", "ap-south-1").strip()
SNS_TOPIC_ARN = os.getenv("SNS_TOPIC_ARN", "").strip()

TABLE_NAMES = {
    "users": os.getenv("MM_USERS_TABLE", "MovieMagic_Users").strip(),
    "movies": os.getenv("MM_MOVIES_TABLE", "MovieMagic_Movies").strip(),
    "theatres": os.getenv("MM_THEATRES_TABLE", "MovieMagic_Theatres").strip(),
    "shows": os.getenv("MM_SHOWS_TABLE", "MovieMagic_Shows").strip(),
    "bookings": os.getenv("MM_BOOKINGS_TABLE", "MovieMagic_Bookings").strip(),
    "notifications": os.getenv(
        "MM_NOTIFICATIONS_TABLE", "MovieMagic_Notifications"
    ).strip(),
}

CONVENIENCE_FEE_RATE = float(os.getenv("CONVENIENCE_FEE_RATE", "0.05"))
MAX_SEATS_PER_BOOKING = int(os.getenv("MAX_SEATS_PER_BOOKING", "8"))

PROMO_CODES = {
    "MAGIC10": {"type": "percent", "value": 10, "max_discount": 200, "min_subtotal": 300, "label": "10% off up to ₹200"},
    "WEEKEND15": {"type": "percent", "value": 15, "max_discount": 250, "min_subtotal": 500, "label": "15% off up to ₹250"},
    "FIRST100": {"type": "flat", "value": 100, "max_discount": 100, "min_subtotal": 350, "label": "Flat ₹100 off"},
}

SEAT_ROWS_TEMPLATE = [
    {"row": "A", "tier": "recliner", "seats": 8},
    {"row": "B", "tier": "prime", "seats": 10},
    {"row": "C", "tier": "prime", "seats": 10},
    {"row": "D", "tier": "prime", "seats": 10},
    {"row": "E", "tier": "regular", "seats": 10},
    {"row": "F", "tier": "regular", "seats": 10},
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("moviemagic")


# ---------------------------------------------------------------------------
# Utilities & Decimal helpers for DynamoDB compatibility
# ---------------------------------------------------------------------------
def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def today_iso(offset_days: int = 0) -> str:
    return (dt.date.today() + dt.timedelta(days=offset_days)).isoformat()


def to_dynamodb_item(obj: Any) -> Any:
    """Convert Python floats recursively to Decimal for DynamoDB."""
    if isinstance(obj, float):
        return decimal.Decimal(str(round(obj, 2)))
    if isinstance(obj, dict):
        return {k: to_dynamodb_item(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [to_dynamodb_item(v) for v in obj]
    return obj


def from_dynamodb_item(obj: Any) -> Any:
    """Convert DynamoDB Decimals back to int/float for JSON serialization."""
    if isinstance(obj, decimal.Decimal):
        if obj % 1 == 0:
            return int(obj)
        return float(obj)
    if isinstance(obj, dict):
        return {k: from_dynamodb_item(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [from_dynamodb_item(v) for v in obj]
    return obj


def generate_seat_catalog(seat_layout: Optional[List[Dict[str, Any]]] = None) -> Dict[str, str]:
    """Return mapping of seat_id (e.g. 'B5') -> tier ('regular'|'prime'|'recliner')."""
    layout = seat_layout or SEAT_ROWS_TEMPLATE
    catalog: Dict[str, str] = {}
    for row_cfg in layout:
        row_label = str(row_cfg["row"]).upper()
        tier = str(row_cfg["tier"]).lower()
        count = int(row_cfg["seats"])
        for num in range(1, count + 1):
            catalog[f"{row_label}{num}"] = tier
    return catalog


def build_default_seat_layout() -> List[Dict[str, Any]]:
    return copy.deepcopy(SEAT_ROWS_TEMPLATE)


def is_valid_email(email: str) -> bool:
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email or ""))


def safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def build_seed_dataset() -> Dict[str, Any]:
    """Create realistic Movie Magic domain data for local demo & optional AWS bootstrap."""
    now = utc_now_iso()
    users = {
        "admin@moviemagic.local": {
            "user_id": "USR-ADMIN01",
            "email": "admin@moviemagic.local",
            "name": "Movie Magic Admin",
            "phone": "+91 98200 10001",
            "city": "Mumbai",
            "role": "admin",
            "sns_subscribed": True,
            "password_hash": generate_password_hash("Admin@123"),
            "created_at": now,
        },
        "alex@moviemagic.local": {
            "user_id": "USR-DEMO01",
            "email": "alex@moviemagic.local",
            "name": "Alex Rao",
            "phone": "+91 98450 22110",
            "city": "Bengaluru",
            "role": "customer",
            "sns_subscribed": True,
            "password_hash": generate_password_hash("Movie@123"),
            "created_at": now,
        },
    }

    movies = {
        "MOV-SOLARIS": {
            "movie_id": "MOV-SOLARIS",
            "title": "Solaris Drift",
            "tagline": "One signal across the rings. No margin for error.",
            "genre": "Sci-Fi",
            "language": "English",
            "duration_mins": 148,
            "rating": 8.9,
            "votes": "142K",
            "certificate": "UA 13+",
            "release_date": today_iso(-12),
            "director": "Ananya Menon",
            "cast": ["Rohan Kulkarni", "Elena Vance", "Kabir Sen", "Maya Lin"],
            "synopsis": (
                "When a deep-space relay station orbiting a ringed amber giant goes dark, "
                "a veteran mission specialist must descend onto a crystalline exoplanet where "
                "time fractures with every solar tide."
            ),
            "poster_url": "/static/images/poster_solaris_drift.svg",
            "banner_url": "/static/images/hero_cinema.svg",
            "trailer_url": "https://www.youtube.com/results?search_query=sci+fi+space+trailer",
            "formats": ["IMAX", "3D", "2D"],
            "status": "now_showing",
            "featured": True,
            "created_at": now,
        },
        "MOV-MIDNIGHT": {
            "movie_id": "MOV-MIDNIGHT",
            "title": "Midnight Protocol",
            "tagline": "Every city keeps secrets beneath the neon rain.",
            "genre": "Action Thriller",
            "language": "English",
            "duration_mins": 134,
            "rating": 8.6,
            "votes": "98K",
            "certificate": "UA 16+",
            "release_date": today_iso(-7),
            "director": "Vikramaditya Nair",
            "cast": ["Dev Sharma", "Nadia Qureshi", "Arjun Khanna", "Tomas Reed"],
            "synopsis": (
                "After a midnight blackout wipes out Mumbai's coastal transit grid, an "
                "ex-cyber detective has until sunrise to stop a rogue protocol engineered "
                "from inside his own precinct."
            ),
            "poster_url": "/static/images/poster_midnight_protocol.svg",
            "banner_url": "/static/images/hero_cinema.svg",
            "trailer_url": "https://www.youtube.com/results?search_query=neo+noir+thriller+trailer",
            "formats": ["2D", "IMAX", "4DX"],
            "status": "now_showing",
            "featured": True,
            "created_at": now,
        },
        "MOV-MONSOON": {
            "movie_id": "MOV-MONSOON",
            "title": "Monsoon Kingdom",
            "tagline": "Carved in sandstone. Tested by the storm.",
            "genre": "Adventure Drama",
            "language": "Hindi",
            "duration_mins": 162,
            "rating": 8.8,
            "votes": "215K",
            "certificate": "UA 13+",
            "release_date": today_iso(-18),
            "director": "Rajeshwar Deshmukh",
            "cast": ["Aarav Mehta", "Priya Krishnan", "Siddharth Verma", "Meera Joshi"],
            "synopsis": (
                "Set high above mist-draped emerald cliffs, a young archivist races the "
                "heaviest monsoon in a century to protect a fortress kingdom's hidden "
                "chronicles from invading mercenaries."
            ),
            "poster_url": "/static/images/poster_monsoon_kingdom.svg",
            "banner_url": "/static/images/hero_cinema.svg",
            "trailer_url": "https://www.youtube.com/results?search_query=historical+adventure+trailer",
            "formats": ["IMAX", "2D"],
            "status": "now_showing",
            "featured": True,
            "created_at": now,
        },
        "MOV-BOMBAY": {
            "movie_id": "MOV-BOMBAY",
            "title": "Echoes of Bombay",
            "tagline": "Two strangers. One monsoon evening by the sea.",
            "genre": "Romance",
            "language": "Hindi",
            "duration_mins": 126,
            "rating": 8.4,
            "votes": "84K",
            "certificate": "U",
            "release_date": today_iso(-5),
            "director": "Tara Sengupta",
            "cast": ["Ishaan Kapoor", "Zoya Merchant", "Farhan Ali", "Ritu Iyer"],
            "synopsis": (
                "A vinyl restorationist and a jazz violinist cross paths along Marine Drive "
                "during a power cut, uncovering a decades-old tape recorded by the city's "
                "forgotten cinema orchestra."
            ),
            "poster_url": "/static/images/poster_echoes_of_bombay.svg",
            "banner_url": "/static/images/hero_cinema.svg",
            "trailer_url": "https://www.youtube.com/results?search_query=romantic+musical+trailer",
            "formats": ["2D"],
            "status": "now_showing",
            "featured": False,
            "created_at": now,
        },
        "MOV-VELVET": {
            "movie_id": "MOV-VELVET",
            "title": "The Velvet Cipher",
            "tagline": "The heist isn't stealing the gem. It's returning it.",
            "genre": "Mystery",
            "language": "Telugu",
            "duration_mins": 139,
            "rating": 8.5,
            "votes": "76K",
            "certificate": "UA 13+",
            "release_date": today_iso(-9),
            "director": "Karthik Reddy",
            "cast": ["Sai Teja", "Anvi Rao", "Prakash N.", "Leela Thomas"],
            "synopsis": (
                "An antique lock-maker recruits three rivals to crack a museum vault in "
                "Hyderabad before midnight, only to discover the emerald key hides coordinates "
                "to a royal treaty."
            ),
            "poster_url": "/static/images/poster_velvet_cipher.svg",
            "banner_url": "/static/images/hero_cinema.svg",
            "trailer_url": "https://www.youtube.com/results?search_query=heist+mystery+trailer",
            "formats": ["2D", "3D"],
            "status": "now_showing",
            "featured": False,
            "created_at": now,
        },
        "MOV-CLOCKWORK": {
            "movie_id": "MOV-CLOCKWORK",
            "title": "Clockwork Sky",
            "tagline": "Adventure begins above the clouds.",
            "genre": "Animation",
            "language": "English",
            "duration_mins": 112,
            "rating": 8.7,
            "votes": "63K",
            "certificate": "U",
            "release_date": today_iso(-3),
            "director": "Neha Chatterjee",
            "cast": ["Aanya Gupta", "Rishi Patel", "Samir Bose", "Chloe Park"],
            "synopsis": (
                "A spirited apprentice engineer launches a lantern-powered wooden airship "
                "to reunite floating sky-islands before the great sunset festival fades out."
            ),
            "poster_url": "/static/images/poster_clockwork_sky.svg",
            "banner_url": "/static/images/hero_cinema.svg",
            "trailer_url": "https://www.youtube.com/results?search_query=animated+fantasy+trailer",
            "formats": ["3D", "2D", "4DX"],
            "status": "now_showing",
            "featured": False,
            "created_at": now,
        },
        "MOV-PEAK": {
            "movie_id": "MOV-PEAK",
            "title": "Peak of Thunder",
            "tagline": "Altitude takes your breath. Courage gives it back.",
            "genre": "Drama",
            "language": "Hindi",
            "duration_mins": 141,
            "rating": 0.0,
            "votes": "49K interested",
            "certificate": "UA 13+",
            "release_date": today_iso(14),
            "director": "Devika Bhat",
            "cast": ["Nikhil Rana", "Simran Gill", "Tenzin Dorje"],
            "synopsis": (
                "Inspired by true alpine expeditions, two estranged siblings attempt a winter "
                "ascent along an uncharted Himalayan ridge to honor their late father."
            ),
            "poster_url": "/static/images/poster_peak_of_thunder.svg",
            "banner_url": "/static/images/hero_cinema.svg",
            "trailer_url": "https://www.youtube.com/results?search_query=mountaineering+drama+trailer",
            "formats": ["IMAX", "2D"],
            "status": "coming_soon",
            "featured": False,
            "created_at": now,
        },
        "MOV-ASHEN": {
            "movie_id": "MOV-ASHEN",
            "title": "Ashen Manor",
            "tagline": "Never follow the lantern on the third floor.",
            "genre": "Mystery",
            "language": "Tamil",
            "duration_mins": 129,
            "rating": 0.0,
            "votes": "38K interested",
            "certificate": "A",
            "release_date": today_iso(24),
            "director": "Surya Narayanan",
            "cast": ["Madhav K.", "Shruti Balan", "Vinay Raj"],
            "synopsis": (
                "An architectural photographer hired to document a mist-bound hill estate "
                "discovers that the manor's blueprints shift after midnight."
            ),
            "poster_url": "/static/images/poster_ashen_manor.svg",
            "banner_url": "/static/images/hero_cinema.svg",
            "trailer_url": "https://www.youtube.com/results?search_query=gothic+mystery+trailer",
            "formats": ["2D"],
            "status": "coming_soon",
            "featured": False,
            "created_at": now,
        },
    }

    theatres = {
        "THT-MUM-1": {
            "theatre_id": "THT-MUM-1",
            "name": "Movie Magic Luxe IMAX",
            "city": "Mumbai",
            "address": "Bandra Kurla Complex, Mumbai",
            "amenities": ["IMAX Laser", "Dolby Atmos", "Recliner Lounge", "Gourmet Café"],
        },
        "THT-MUM-2": {
            "theatre_id": "THT-MUM-2",
            "name": "CineSquare Marine Plaza",
            "city": "Mumbai",
            "address": "Lower Parel, Mumbai",
            "amenities": ["4DX", "Dolby Atmos", "Valet Parking"],
        },
        "THT-BLR-1": {
            "theatre_id": "THT-BLR-1",
            "name": "Starlight Multiplex Orion",
            "city": "Bengaluru",
            "address": "Rajajinagar, Bengaluru",
            "amenities": ["IMAX", "Dolby Atmos", "Quick Bites"],
        },
        "THT-BLR-2": {
            "theatre_id": "THT-BLR-2",
            "name": "Prism Screens Indiranagar",
            "city": "Bengaluru",
            "address": "100 Feet Road, Indiranagar",
            "amenities": ["4K Laser", "Recliner Seats", "EV Parking"],
        },
        "THT-HYD-1": {
            "theatre_id": "THT-HYD-1",
            "name": "Grand Meridian Banjara",
            "city": "Hyderabad",
            "address": "Banjara Hills, Hyderabad",
            "amenities": ["Dolby Atmos", "IMAX", "Café Lounge"],
        },
        "THT-HYD-2": {
            "theatre_id": "THT-HYD-2",
            "name": "Velocity Plex HITEC",
            "city": "Hyderabad",
            "address": "Madhapur, Hyderabad",
            "amenities": ["3D Laser", "Prime Recliners", "Food Court"],
        },
        "THT-DEL-1": {
            "theatre_id": "THT-DEL-1",
            "name": "Regal Dome CyberHub",
            "city": "Delhi NCR",
            "address": "DLF CyberHub, Gurugram",
            "amenities": ["IMAX", "4DX", "Dolby Atmos"],
        },
        "THT-DEL-2": {
            "theatre_id": "THT-DEL-2",
            "name": "Capital Cinema Saket",
            "city": "Delhi NCR",
            "address": "Select Citywalk, Saket, New Delhi",
            "amenities": ["4K Laser", "VIP Lounge", "Parking"],
        },
    }

    shows: Dict[str, Any] = {}
    day_offsets = [0, 1, 2, 3]
    show_blueprints = [
        ("MOV-SOLARIS", "THT-MUM-1", "Screen 1 • IMAX", "10:30 AM", "IMAX", "English", {"regular": 260, "prime": 360, "recliner": 560}, ["A3", "A4", "B4", "B5", "B6", "C4", "C5", "D5"]),
        ("MOV-SOLARIS", "THT-MUM-1", "Screen 1 • IMAX", "07:15 PM", "IMAX", "English", {"regular": 320, "prime": 440, "recliner": 650}, ["A2", "A3", "A4", "A5", "B2", "B3", "B4", "B5", "B6", "B7", "C3", "C4", "C5", "C6", "D4", "D5", "E5", "E6"]),
        ("MOV-SOLARIS", "THT-BLR-1", "Screen 2 • IMAX", "04:00 PM", "IMAX", "English", {"regular": 280, "prime": 390, "recliner": 590}, ["B5", "B6", "C5", "C6", "D4", "D5", "A4", "A5"]),
        ("MOV-SOLARIS", "THT-HYD-1", "Screen 1 • Atmos", "06:30 PM", "3D", "English", {"regular": 220, "prime": 310, "recliner": 480}, ["B3", "B4", "C5", "C6", "A4"]),
        ("MOV-SOLARIS", "THT-DEL-1", "Audi 1 • IMAX", "09:15 PM", "IMAX", "English", {"regular": 300, "prime": 420, "recliner": 620}, ["A3", "A4", "B4", "B5", "C4", "C5", "C6", "D5", "D6"]),

        ("MOV-MIDNIGHT", "THT-MUM-2", "Audi 3 • 4DX", "01:45 PM", "4DX", "English", {"regular": 290, "prime": 390, "recliner": 540}, ["B4", "B5", "C4", "C5", "D5", "D6"]),
        ("MOV-MIDNIGHT", "THT-MUM-1", "Screen 2 • Atmos", "09:45 PM", "2D", "English", {"regular": 250, "prime": 340, "recliner": 510}, ["A5", "A6", "B5", "B6", "C6", "C7"]),
        ("MOV-MIDNIGHT", "THT-BLR-2", "Screen 1 • Laser", "07:00 PM", "2D", "English", {"regular": 240, "prime": 330, "recliner": 490}, ["A3", "A4", "B4", "B5", "B6", "C4", "C5", "D4", "D5", "E4", "E5"]),
        ("MOV-MIDNIGHT", "THT-DEL-1", "Audi 2 • 4DX", "05:30 PM", "4DX", "English", {"regular": 310, "prime": 420, "recliner": 600}, ["B3", "B4", "C3", "C4"]),
        ("MOV-MIDNIGHT", "THT-HYD-2", "Screen 3 • Atmos", "08:45 PM", "2D", "English", {"regular": 200, "prime": 280, "recliner": 430}, ["C4", "C5", "D5", "D6"]),

        ("MOV-MONSOON", "THT-MUM-1", "Screen 3 • Atmos", "03:15 PM", "2D", "Hindi", {"regular": 230, "prime": 320, "recliner": 480}, ["A3", "A4", "B4", "B5", "C5", "C6"]),
        ("MOV-MONSOON", "THT-MUM-2", "Audi 1 • IMAX", "06:45 PM", "IMAX", "Hindi", {"regular": 310, "prime": 420, "recliner": 610}, ["A2", "A3", "A4", "B3", "B4", "B5", "B6", "C3", "C4", "C5", "C6", "D4", "D5", "D6"]),
        ("MOV-MONSOON", "THT-BLR-1", "Screen 1 • Atmos", "07:30 PM", "2D", "Hindi", {"regular": 250, "prime": 350, "recliner": 520}, ["B4", "B5", "C4", "C5", "C6"]),
        ("MOV-MONSOON", "THT-DEL-2", "Gold Screen 1", "04:30 PM", "2D", "Hindi", {"regular": 260, "prime": 360, "recliner": 550}, ["A4", "A5", "B5", "B6", "D3", "D4"]),
        ("MOV-MONSOON", "THT-HYD-1", "Screen 2 • IMAX", "09:00 PM", "IMAX", "Hindi", {"regular": 240, "prime": 330, "recliner": 490}, ["B5", "B6", "C5", "C6", "A5", "A6"]),

        ("MOV-BOMBAY", "THT-MUM-2", "Audi 2 • Classic", "05:00 PM", "2D", "Hindi", {"regular": 190, "prime": 270, "recliner": 420}, ["A4", "A5", "C4", "C5"]),
        ("MOV-BOMBAY", "THT-BLR-2", "Screen 2 • Luxe", "08:15 PM", "2D", "Hindi", {"regular": 220, "prime": 300, "recliner": 460}, ["B4", "B5", "D4", "D5"]),
        ("MOV-BOMBAY", "THT-DEL-2", "Screen 3 • Atmos", "02:30 PM", "2D", "Hindi", {"regular": 210, "prime": 290, "recliner": 440}, ["C5", "C6"]),

        ("MOV-VELVET", "THT-HYD-1", "Screen 3 • 3D", "03:45 PM", "3D", "Telugu", {"regular": 180, "prime": 260, "recliner": 410}, ["A3", "A4", "B3", "B4", "B5", "C4", "C5"]),
        ("MOV-VELVET", "THT-HYD-2", "Screen 1 • Laser", "07:15 PM", "2D", "Telugu", {"regular": 190, "prime": 270, "recliner": 420}, ["B4", "B5", "B6", "C3", "C4", "C5", "D4", "D5"]),
        ("MOV-VELVET", "THT-BLR-1", "Screen 4 • Atmos", "05:45 PM", "2D", "Telugu", {"regular": 230, "prime": 320, "recliner": 470}, ["B5", "B6", "C5"]),
        ("MOV-VELVET", "THT-MUM-2", "Audi 4 • Classic", "08:30 PM", "2D", "Telugu", {"regular": 220, "prime": 300, "recliner": 450}, ["C4", "C5"]),

        ("MOV-CLOCKWORK", "THT-BLR-1", "Screen 3 • 3D", "11:15 AM", "3D", "English", {"regular": 210, "prime": 290, "recliner": 450}, ["B3", "B4", "B5", "B6", "C3", "C4", "C5", "C6"]),
        ("MOV-CLOCKWORK", "THT-MUM-1", "Screen 4 • 3D", "12:30 PM", "3D", "English", {"regular": 230, "prime": 310, "recliner": 470}, ["B4", "B5", "C4", "C5", "D4"]),
        ("MOV-CLOCKWORK", "THT-DEL-1", "Audi 3 • 4DX", "01:00 PM", "4DX", "English", {"regular": 260, "prime": 350, "recliner": 510}, ["A3", "A4", "B4", "B5"]),
        ("MOV-CLOCKWORK", "THT-HYD-2", "Screen 2 • 3D", "04:15 PM", "3D", "English", {"regular": 190, "prime": 260, "recliner": 400}, ["C5", "C6"]),
    ]

    for d_offset in day_offsets:
        show_date = today_iso(d_offset)
        for idx, (m_id, t_id, screen_name, show_time, fmt, lang, prices, seed_booked) in enumerate(show_blueprints, start=1):
            theatre = theatres[t_id]
            show_id = f"SHW-{show_date.replace('-', '')}-{idx:02d}"
            layout = build_default_seat_layout()
            total_seats = sum(r["seats"] for r in layout)
            booked = list(seed_booked) if d_offset == 0 else list(seed_booked[: max(2, len(seed_booked) // 2)])
            shows[show_id] = {
                "show_id": show_id,
                "movie_id": m_id,
                "theatre_id": t_id,
                "theatre_name": theatre["name"],
                "city": theatre["city"],
                "screen_name": screen_name,
                "show_date": show_date,
                "show_time": show_time,
                "format": fmt,
                "language": lang,
                "prices": prices,
                "seat_layout": layout,
                "total_seats": total_seats,
                "booked_seats": sorted(set(booked)),
                "version": 1,
                "created_at": now,
            }

    sample_show_id = f"SHW-{today_iso(0).replace('-', '')}-03"
    sample_show = shows[sample_show_id]
    sample_booking = {
        "booking_id": "MM-2026-DEMO01",
        "user_email": "alex@moviemagic.local",
        "user_name": "Alex Rao",
        "show_id": sample_show_id,
        "movie_id": "MOV-SOLARIS",
        "movie_title": "Solaris Drift",
        "movie_poster": "/static/images/poster_solaris_drift.svg",
        "theatre_id": sample_show["theatre_id"],
        "theatre_name": sample_show["theatre_name"],
        "city": sample_show["city"],
        "screen_name": sample_show["screen_name"],
        "show_date": sample_show["show_date"],
        "show_time": sample_show["show_time"],
        "format": sample_show["format"],
        "language": sample_show["language"],
        "seats": ["B5", "B6"],
        "seat_breakdown": [{"seat": "B5", "tier": "prime", "price": 390}, {"seat": "B6", "tier": "prime", "price": 390}],
        "subtotal": 780,
        "convenience_fee": 39,
        "discount": 0,
        "promo_code": "",
        "total_amount": 819,
        "status": "CONFIRMED",
        "payment_method": "UPI",
        "payment_ref": "PAY-DEMO9102",
        "sns_message_id": "LOCAL-SNS-DEMO01",
        "sns_channel": "LOCAL_SIMULATED",
        "created_at": now,
        "updated_at": now,
    }

    notifications = {
        "NTF-DEMO01": {
            "notification_id": "NTF-DEMO01",
            "event_type": "BOOKING_CONFIRMED",
            "recipient_email": "alex@moviemagic.local",
            "subject": "Movie Magic Ticket Confirmed • Solaris Drift (MM-2026-DEMO01)",
            "message": (
                "Your Movie Magic booking MM-2026-DEMO01 is confirmed!\n"
                f"Movie: Solaris Drift ({sample_show['format']}, English)\n"
                f"Theatre: {sample_show['theatre_name']}, {sample_show['city']}\n"
                f"Showtime: {sample_show['show_date']} at {sample_show['show_time']}\n"
                "Seats: B5, B6\n"
                "Total Paid: ₹819\n"
                "Please arrive 15 minutes before showtime and show your e-ticket QR."
            ),
            "channel": "LOCAL_SIMULATED",
            "sns_message_id": "LOCAL-SNS-DEMO01",
            "status": "DELIVERED_SIMULATED",
            "booking_id": "MM-2026-DEMO01",
            "created_at": now,
        }
    }

    return {
        "users": users,
        "movies": movies,
        "theatres": theatres,
        "shows": shows,
        "bookings": {"MM-2026-DEMO01": sample_booking},
        "notifications": notifications,
    }


# ---------------------------------------------------------------------------
# Local Persistent JSON Store (Thread-safe, Atomic writes)
# ---------------------------------------------------------------------------
class LocalDemoStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.RLock()
        self.mode = "local"
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not self.path.exists():
                seed = build_seed_dataset()
                self._write_raw(seed)
                logger.info("Initialized local demo database at %s", self.path)
            else:
                try:
                    data = self._read_raw()
                    for col in ("users", "movies", "theatres", "shows", "bookings", "notifications"):
                        if col not in data or not isinstance(data[col], dict):
                            data[col] = {}
                    # Keep demo shows fresh if all seeded show dates are in the past
                    if data["shows"]:
                        max_date = max(s.get("show_date", "") for s in data["shows"].values())
                        if max_date < today_iso(0):
                            logger.info("Existing demo shows are outdated (%s); refreshing future shows.", max_date)
                            fresh = build_seed_dataset()
                            data["shows"] = fresh["shows"]
                            self._write_raw(data)
                except (json.JSONDecodeError, OSError) as exc:
                    logger.warning("Local demo store corrupted (%s); recreating seed data.", exc)
                    self._write_raw(build_seed_dataset())

    def _read_raw(self) -> Dict[str, Any]:
        with open(self.path, "r", encoding="utf-8") as fh:
            return json.load(fh)

    def _write_raw(self, data: Dict[str, Any]) -> None:
        tmp_path = self.path.with_suffix(".tmp")
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp_path, self.path)

    # Users
    def get_user(self, email: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            user = self._read_raw()["users"].get(email.lower())
            return copy.deepcopy(user) if user else None

    def create_user(self, user: Dict[str, Any]) -> bool:
        with self.lock:
            data = self._read_raw()
            key = user["email"].lower()
            if key in data["users"]:
                return False
            data["users"][key] = user
            self._write_raw(data)
            return True

    def update_user(self, email: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        with self.lock:
            data = self._read_raw()
            key = email.lower()
            if key not in data["users"]:
                return None
            data["users"][key].update(updates)
            self._write_raw(data)
            return copy.deepcopy(data["users"][key])

    def list_users(self) -> List[Dict[str, Any]]:
        with self.lock:
            return copy.deepcopy(list(self._read_raw()["users"].values()))

    # Movies
    def list_movies(self) -> List[Dict[str, Any]]:
        with self.lock:
            return copy.deepcopy(list(self._read_raw()["movies"].values()))

    def get_movie(self, movie_id: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            item = self._read_raw()["movies"].get(movie_id)
            return copy.deepcopy(item) if item else None

    def save_movie(self, movie: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            data = self._read_raw()
            data["movies"][movie["movie_id"]] = movie
            self._write_raw(data)
            return copy.deepcopy(movie)

    def delete_movie(self, movie_id: str) -> bool:
        with self.lock:
            data = self._read_raw()
            if movie_id not in data["movies"]:
                return False
            del data["movies"][movie_id]
            # Remove shows for deleted movie
            for sid in [k for k, v in data["shows"].items() if v.get("movie_id") == movie_id]:
                del data["shows"][sid]
            self._write_raw(data)
            return True

    # Theatres
    def list_theatres(self) -> List[Dict[str, Any]]:
        with self.lock:
            return copy.deepcopy(list(self._read_raw()["theatres"].values()))

    def get_theatre(self, theatre_id: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            item = self._read_raw()["theatres"].get(theatre_id)
            return copy.deepcopy(item) if item else None

    # Shows
    def list_shows(self) -> List[Dict[str, Any]]:
        with self.lock:
            return copy.deepcopy(list(self._read_raw()["shows"].values()))

    def get_show(self, show_id: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            item = self._read_raw()["shows"].get(show_id)
            return copy.deepcopy(item) if item else None

    def save_show(self, show: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            data = self._read_raw()
            data["shows"][show["show_id"]] = show
            self._write_raw(data)
            return copy.deepcopy(show)

    def delete_show(self, show_id: str) -> bool:
        with self.lock:
            data = self._read_raw()
            if show_id not in data["shows"]:
                return False
            del data["shows"][show_id]
            self._write_raw(data)
            return True

    def reserve_seats(self, show_id: str, seats: List[str]) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        with self.lock:
            data = self._read_raw()
            show = data["shows"].get(show_id)
            if not show:
                return False, "Show not found.", None
            catalog = generate_seat_catalog(show.get("seat_layout"))
            invalid = [s for s in seats if s not in catalog]
            if invalid:
                return False, f"Invalid seat selection: {', '.join(invalid)}.", None
            booked_set = set(show.get("booked_seats", []))
            conflicts = sorted(booked_set.intersection(seats))
            if conflicts:
                return False, f"Seats already booked: {', '.join(conflicts)}. Please choose different seats.", None
            show["booked_seats"] = sorted(booked_set.union(seats))
            show["version"] = int(show.get("version", 1)) + 1
            self._write_raw(data)
            return True, "Seats reserved.", copy.deepcopy(show)

    def release_seats(self, show_id: str, seats: List[str]) -> bool:
        with self.lock:
            data = self._read_raw()
            show = data["shows"].get(show_id)
            if not show:
                return False
            booked_set = set(show.get("booked_seats", []))
            show["booked_seats"] = sorted(booked_set.difference(seats))
            show["version"] = int(show.get("version", 1)) + 1
            self._write_raw(data)
            return True

    # Bookings
    def list_bookings(self, user_email: Optional[str] = None) -> List[Dict[str, Any]]:
        with self.lock:
            items = list(self._read_raw()["bookings"].values())
            if user_email:
                items = [b for b in items if b.get("user_email", "").lower() == user_email.lower()]
            items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
            return copy.deepcopy(items)

    def get_booking(self, booking_id: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            item = self._read_raw()["bookings"].get(booking_id)
            return copy.deepcopy(item) if item else None

    def save_booking(self, booking: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            data = self._read_raw()
            data["bookings"][booking["booking_id"]] = booking
            self._write_raw(data)
            return copy.deepcopy(booking)

    # Notifications
    def list_notifications(self) -> List[Dict[str, Any]]:
        with self.lock:
            items = list(self._read_raw()["notifications"].values())
            items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
            return copy.deepcopy(items)

    def save_notification(self, notification: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            data = self._read_raw()
            data["notifications"][notification["notification_id"]] = notification
            self._write_raw(data)
            return copy.deepcopy(notification)


# ---------------------------------------------------------------------------
# AWS DynamoDB Store (Uses Boto3 default credential chain / EC2 IAM role)
# ---------------------------------------------------------------------------
class DynamoDBStore:
    def __init__(self, region: str, table_names: Dict[str, str]) -> None:
        if not BOTO3_AVAILABLE:
            raise RuntimeError("boto3 is not installed.")
        boto_cfg = BotoConfig(
            region_name=region,
            connect_timeout=3,
            read_timeout=5,
            retries={"max_attempts": 2, "mode": "standard"},
        )
        # No hardcoded credentials: Boto3 automatically uses EC2 IAM instance profile
        self.resource = boto3.resource("dynamodb", region_name=region, config=boto_cfg)
        self.client = boto3.client("dynamodb", region_name=region, config=boto_cfg)
        self.table_names = table_names
        self.tables = {k: self.resource.Table(name) for k, name in table_names.items()}
        self.mode = "aws"
        self.verify_tables()

    def verify_tables(self) -> None:
        for key, name in self.table_names.items():
            resp = self.client.describe_table(TableName=name)
            status = resp.get("Table", {}).get("TableStatus", "UNKNOWN")
            if status not in ("ACTIVE", "UPDATING"):
                raise RuntimeError(f"DynamoDB table '{name}' ({key}) status is {status}")
        logger.info("Verified all %d DynamoDB tables in %s.", len(self.table_names), self.client.meta.region_name)

    def _scan_all(self, table_key: str) -> List[Dict[str, Any]]:
        table = self.tables[table_key]
        items: List[Dict[str, Any]] = []
        resp = table.scan()
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
            items.extend(resp.get("Items", []))
        return [from_dynamodb_item(i) for i in items]

    def seed_if_empty(self) -> None:
        """Optionally populate demo catalog when DynamoDB tables are brand new."""
        if not self.list_movies():
            logger.info("DynamoDB MovieMagic_Movies is empty; seeding initial catalog.")
            seed = build_seed_dataset()
            for col, table_key in (
                ("users", "users"),
                ("movies", "movies"),
                ("theatres", "theatres"),
                ("shows", "shows"),
                ("bookings", "bookings"),
                ("notifications", "notifications"),
            ):
                table = self.tables[table_key]
                with table.batch_writer() as batch:
                    for item in seed[col].values():
                        batch.put_item(Item=to_dynamodb_item(item))

    # Users (PK: email)
    def get_user(self, email: str) -> Optional[Dict[str, Any]]:
        resp = self.tables["users"].get_item(Key={"email": email.lower()})
        item = resp.get("Item")
        return from_dynamodb_item(item) if item else None

    def create_user(self, user: Dict[str, Any]) -> bool:
        item = to_dynamodb_item(user)
        item["email"] = user["email"].lower()
        try:
            self.tables["users"].put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(email)",
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def update_user(self, email: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not updates:
            return self.get_user(email)
        expr_parts = []
        expr_names = {}
        expr_vals = {}
        for idx, (k, v) in enumerate(updates.items()):
            nk = f"#f{idx}"
            vk = f":v{idx}"
            expr_parts.append(f"{nk} = {vk}")
            expr_names[nk] = k
            expr_vals[vk] = to_dynamodb_item(v)
        resp = self.tables["users"].update_item(
            Key={"email": email.lower()},
            UpdateExpression="SET " + ", ".join(expr_parts),
            ExpressionAttributeNames=expr_names,
            ExpressionAttributeValues=expr_vals,
            ReturnValues="ALL_NEW",
        )
        attrs = resp.get("Attributes")
        return from_dynamodb_item(attrs) if attrs else None

    def list_users(self) -> List[Dict[str, Any]]:
        return self._scan_all("users")

    # Movies (PK: movie_id)
    def list_movies(self) -> List[Dict[str, Any]]:
        return self._scan_all("movies")

    def get_movie(self, movie_id: str) -> Optional[Dict[str, Any]]:
        resp = self.tables["movies"].get_item(Key={"movie_id": movie_id})
        item = resp.get("Item")
        return from_dynamodb_item(item) if item else None

    def save_movie(self, movie: Dict[str, Any]) -> Dict[str, Any]:
        self.tables["movies"].put_item(Item=to_dynamodb_item(movie))
        return copy.deepcopy(movie)

    def delete_movie(self, movie_id: str) -> bool:
        if not self.get_movie(movie_id):
            return False
        self.tables["movies"].delete_item(Key={"movie_id": movie_id})
        for show in self.list_shows():
            if show.get("movie_id") == movie_id:
                self.tables["shows"].delete_item(Key={"show_id": show["show_id"]})
        return True

    # Theatres (PK: theatre_id)
    def list_theatres(self) -> List[Dict[str, Any]]:
        return self._scan_all("theatres")

    def get_theatre(self, theatre_id: str) -> Optional[Dict[str, Any]]:
        resp = self.tables["theatres"].get_item(Key={"theatre_id": theatre_id})
        item = resp.get("Item")
        return from_dynamodb_item(item) if item else None

    # Shows (PK: show_id) with optimistic locking for atomic seat reservation
    def list_shows(self) -> List[Dict[str, Any]]:
        return self._scan_all("shows")

    def get_show(self, show_id: str) -> Optional[Dict[str, Any]]:
        resp = self.tables["shows"].get_item(Key={"show_id": show_id})
        item = resp.get("Item")
        return from_dynamodb_item(item) if item else None

    def save_show(self, show: Dict[str, Any]) -> Dict[str, Any]:
        self.tables["shows"].put_item(Item=to_dynamodb_item(show))
        return copy.deepcopy(show)

    def delete_show(self, show_id: str) -> bool:
        if not self.get_show(show_id):
            return False
        self.tables["shows"].delete_item(Key={"show_id": show_id})
        return True

    def reserve_seats(self, show_id: str, seats: List[str]) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        for _attempt in range(5):
            show = self.get_show(show_id)
            if not show:
                return False, "Show not found.", None
            catalog = generate_seat_catalog(show.get("seat_layout"))
            invalid = [s for s in seats if s not in catalog]
            if invalid:
                return False, f"Invalid seat selection: {', '.join(invalid)}.", None
            booked_set = set(show.get("booked_seats", []))
            conflicts = sorted(booked_set.intersection(seats))
            if conflicts:
                return False, f"Seats already booked: {', '.join(conflicts)}. Please choose different seats.", None

            current_version = int(show.get("version", 1))
            new_booked = sorted(booked_set.union(seats))
            try:
                resp = self.tables["shows"].update_item(
                    Key={"show_id": show_id},
                    UpdateExpression="SET booked_seats = :bs, version = :nv",
                    ConditionExpression="version = :cv",
                    ExpressionAttributeValues={
                        ":bs": new_booked,
                        ":nv": decimal.Decimal(current_version + 1),
                        ":cv": decimal.Decimal(current_version),
                    },
                    ReturnValues="ALL_NEW",
                )
                return True, "Seats reserved.", from_dynamodb_item(resp.get("Attributes"))
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                    continue
                raise
        return False, "High booking traffic detected. Please retry seat selection.", None

    def release_seats(self, show_id: str, seats: List[str]) -> bool:
        for _attempt in range(5):
            show = self.get_show(show_id)
            if not show:
                return False
            booked_set = set(show.get("booked_seats", []))
            current_version = int(show.get("version", 1))
            new_booked = sorted(booked_set.difference(seats))
            try:
                self.tables["shows"].update_item(
                    Key={"show_id": show_id},
                    UpdateExpression="SET booked_seats = :bs, version = :nv",
                    ConditionExpression="version = :cv",
                    ExpressionAttributeValues={
                        ":bs": new_booked,
                        ":nv": decimal.Decimal(current_version + 1),
                        ":cv": decimal.Decimal(current_version),
                    },
                )
                return True
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                    continue
                raise
        return False

    # Bookings (PK: booking_id)
    def list_bookings(self, user_email: Optional[str] = None) -> List[Dict[str, Any]]:
        items = self._scan_all("bookings")
        if user_email:
            items = [b for b in items if b.get("user_email", "").lower() == user_email.lower()]
        items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        return items

    def get_booking(self, booking_id: str) -> Optional[Dict[str, Any]]:
        resp = self.tables["bookings"].get_item(Key={"booking_id": booking_id})
        item = resp.get("Item")
        return from_dynamodb_item(item) if item else None

    def save_booking(self, booking: Dict[str, Any]) -> Dict[str, Any]:
        self.tables["bookings"].put_item(Item=to_dynamodb_item(booking))
        return copy.deepcopy(booking)

    # Notifications (PK: notification_id)
    def list_notifications(self) -> List[Dict[str, Any]]:
        items = self._scan_all("notifications")
        items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        return items

    def save_notification(self, notification: Dict[str, Any]) -> Dict[str, Any]:
        self.tables["notifications"].put_item(Item=to_dynamodb_item(notification))
        return copy.deepcopy(notification)


# ---------------------------------------------------------------------------
# Amazon SNS Notification Service (with clear local simulation fallback)
# ---------------------------------------------------------------------------
class NotificationService:
    def __init__(self, store: Any, use_aws: bool, region: str, topic_arn: str) -> None:
        self.store = store
        self.region = region
        self.topic_arn = topic_arn
        self.sns_client = None
        self.mode = "local"

        if use_aws and topic_arn and BOTO3_AVAILABLE:
            try:
                boto_cfg = BotoConfig(region_name=region, connect_timeout=3, read_timeout=5)
                self.sns_client = boto3.client("sns", region_name=region, config=boto_cfg)
                self.mode = "aws"
                logger.info("Amazon SNS integration enabled for topic %s", topic_arn)
            except (BotoCoreError, ClientError, NoCredentialsError) as exc:
                logger.warning("SNS client initialization failed (%s); falling back to simulation.", exc)
        else:
            logger.info("SNS running in local simulation mode (no SNS_TOPIC_ARN configured or local mode active).")

    def send(
        self,
        event_type: str,
        recipient_email: str,
        subject: str,
        message: str,
        booking_id: str = "",
    ) -> Dict[str, Any]:
        notification_id = f"NTF-{uuid.uuid4().hex[:8].upper()}"
        channel = "LOCAL_SIMULATED"
        sns_message_id = f"LOCAL-SNS-{uuid.uuid4().hex[:8].upper()}"
        status = "DELIVERED_SIMULATED"
        error_detail = ""

        if self.mode == "aws" and self.sns_client and self.topic_arn:
            try:
                resp = self.sns_client.publish(
                    TopicArn=self.topic_arn,
                    Subject=subject[:100],
                    Message=message,
                    MessageAttributes={
                        "event_type": {"DataType": "String", "StringValue": event_type},
                        "recipient_email": {"DataType": "String", "StringValue": recipient_email},
                        **({"booking_id": {"DataType": "String", "StringValue": booking_id}} if booking_id else {}),
                    },
                )
                sns_message_id = resp.get("MessageId", sns_message_id)
                channel = "AWS_SNS"
                status = "PUBLISHED_SNS"
                logger.info("Published SNS %s message %s for %s", event_type, sns_message_id, recipient_email)
            except (BotoCoreError, ClientError, NoCredentialsError) as exc:
                error_detail = str(exc)
                channel = "AWS_SNS_FALLBACK_LOCAL"
                status = "SNS_ERROR_LOGGED"
                logger.error("Failed to publish SNS notification (%s): %s", event_type, exc)
        else:
            logger.info("[SNS SIMULATED] %s -> %s | %s", event_type, recipient_email, subject)

        record = {
            "notification_id": notification_id,
            "event_type": event_type,
            "recipient_email": recipient_email,
            "subject": subject,
            "message": message,
            "channel": channel,
            "sns_message_id": sns_message_id,
            "status": status,
            "booking_id": booking_id,
            "error": error_detail,
            "created_at": utc_now_iso(),
        }
        try:
            self.store.save_notification(record)
        except Exception as exc:
            logger.error("Unable to persist notification record: %s", exc)
        return record

    def subscribe_email(self, email: str) -> Dict[str, Any]:
        if self.mode == "aws" and self.sns_client and self.topic_arn:
            try:
                resp = self.sns_client.subscribe(
                    TopicArn=self.topic_arn,
                    Protocol="email",
                    Endpoint=email,
                )
                return {
                    "ok": True,
                    "channel": "AWS_SNS",
                    "subscription_arn": resp.get("SubscriptionArn", "pending confirmation"),
                    "message": f"AWS SNS confirmation email sent to {email}. Please click the confirmation link in your inbox.",
                }
            except (BotoCoreError, ClientError, NoCredentialsError) as exc:
                logger.error("SNS subscribe failed for %s: %s", email, exc)
                return {
                    "ok": False,
                    "channel": "AWS_SNS",
                    "message": f"SNS subscription failed: {exc}",
                }
        return {
            "ok": True,
            "channel": "LOCAL_SIMULATED",
            "subscription_arn": f"arn:aws:sns:{self.region}:000000000000:MovieMagic-Local:{uuid.uuid4().hex[:8]}",
            "message": f"Local Demo Mode: {email} subscribed to simulated Movie Magic SNS alerts.",
        }


# ---------------------------------------------------------------------------
# Backend initialization (clean separation between AWS mode & Local Demo mode)
# ---------------------------------------------------------------------------
def initialize_backends() -> Tuple[Any, NotificationService, str]:
    mode_reason = ""
    if APP_MODE_REQUESTED in ("aws", "auto") and BOTO3_AVAILABLE:
        try:
            store = DynamoDBStore(AWS_REGION, TABLE_NAMES)
            store.seed_if_empty()
            notifier = NotificationService(store, True, AWS_REGION, SNS_TOPIC_ARN)
            return store, notifier, "aws"
        except Exception as exc:
            mode_reason = str(exc)
            if APP_MODE_REQUESTED == "aws":
                logger.error("APP_MODE=aws requested, but AWS initialization failed: %s", exc)
                raise
            logger.info("AWS DynamoDB unavailable in auto mode (%s). Switching to Local Demo Mode.", exc)

    store = LocalDemoStore(LOCAL_DATA_PATH)
    notifier = NotificationService(store, False, AWS_REGION, "")
    if mode_reason:
        logger.info("Running in Local Demo Mode (%s).", mode_reason)
    else:
        logger.info("Running in Local Demo Mode using %s.", LOCAL_DATA_PATH)
    return store, notifier, "local"


# ---------------------------------------------------------------------------
# Flask App Creation & Middleware
# ---------------------------------------------------------------------------
app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

store, notifier, ACTIVE_MODE = initialize_backends()


def sanitize_user(user: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not user:
        return None
    return {
        "user_id": user.get("user_id", ""),
        "email": user.get("email", ""),
        "name": user.get("name", ""),
        "phone": user.get("phone", ""),
        "city": user.get("city", "Mumbai"),
        "role": user.get("role", "customer"),
        "sns_subscribed": bool(user.get("sns_subscribed", True)),
        "created_at": user.get("created_at", ""),
    }


def get_current_user() -> Optional[Dict[str, Any]]:
    email = session.get("user_email")
    if not email:
        return None
    try:
        user = store.get_user(email)
    except Exception as exc:
        logger.error("Failed reading current user: %s", exc)
        return None
    return sanitize_user(user)


def get_available_cities() -> List[str]:
    try:
        cities = sorted({t.get("city", "") for t in store.list_theatres() if t.get("city")})
    except Exception:
        cities = []
    return cities or ["Mumbai", "Bengaluru", "Hyderabad", "Delhi NCR"]


def login_required_api(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify({"error": "Please sign in to continue.", "code": "AUTH_REQUIRED"}), 401
        return fn(user, *args, **kwargs)

    return wrapper


def admin_required_api(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify({"error": "Authentication required.", "code": "AUTH_REQUIRED"}), 401
        if user.get("role") != "admin":
            return jsonify({"error": "Administrator privileges required.", "code": "FORBIDDEN"}), 403
        return fn(user, *args, **kwargs)

    return wrapper


def compute_show_occupancy(show: Dict[str, Any]) -> Dict[str, Any]:
    total = int(show.get("total_seats") or len(generate_seat_catalog(show.get("seat_layout"))))
    booked_count = len(show.get("booked_seats", []))
    available = max(0, total - booked_count)
    pct = round((booked_count / total) * 100, 1) if total > 0 else 0
    if available == 0:
        label = "sold_out"
        status_text = "Sold Out"
    elif pct >= 70:
        label = "almost_full"
        status_text = "Almost Full"
    elif pct >= 35:
        label = "filling_fast"
        status_text = "Filling Fast"
    else:
        label = "available"
        status_text = "Available"
    return {
        "total_seats": total,
        "booked_count": booked_count,
        "available_seats": available,
        "occupancy_pct": pct,
        "availability_state": label,
        "availability_text": status_text,
    }


def calculate_booking_pricing(show: Dict[str, Any], seats: List[str], promo_code: str = "") -> Tuple[List[Dict[str, Any]], float, float, float, float, str, str]:
    """Calculate authoritative server-side pricing for selected seats."""
    catalog = generate_seat_catalog(show.get("seat_layout"))
    prices = show.get("prices", {"regular": 200, "prime": 300, "recliner": 450})
    breakdown: List[Dict[str, Any]] = []
    subtotal = 0.0
    for seat in sorted(set(seats)):
        tier = catalog[seat]
        price = float(prices.get(tier, prices.get("regular", 200)))
        subtotal += price
        breakdown.append({"seat": seat, "tier": tier, "price": round(price, 2)})

    promo_applied = ""
    promo_note = ""
    discount = 0.0
    code = (promo_code or "").strip().upper()
    if code:
        promo = PROMO_CODES.get(code)
        if not promo:
            promo_note = f"Promo code '{code}' is invalid."
        elif subtotal < promo["min_subtotal"]:
            promo_note = f"Promo '{code}' requires a minimum subtotal of ₹{promo['min_subtotal']}."
        else:
            if promo["type"] == "percent":
                discount = min(subtotal * promo["value"] / 100.0, float(promo["max_discount"]))
            else:
                discount = float(promo["value"])
            discount = round(min(discount, subtotal), 2)
            promo_applied = code
            promo_note = f"Applied {code}: {promo['label']}"

    convenience_fee = round(subtotal * CONVENIENCE_FEE_RATE, 2)
    total_amount = round(max(0.0, subtotal + convenience_fee - discount), 2)
    return breakdown, round(subtotal, 2), convenience_fee, discount, total_amount, promo_applied, promo_note


@app.context_processor
def inject_globals():
    selected_city = session.get("selected_city", "All Cities")
    return {
        "current_user": get_current_user(),
        "app_mode": ACTIVE_MODE,
        "sns_mode": notifier.mode,
        "aws_region": AWS_REGION,
        "cities": get_available_cities(),
        "selected_city": selected_city,
        "promo_codes": PROMO_CODES,
    }


@app.after_request
def add_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


# ---------------------------------------------------------------------------
# HTML Page Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/movies/<movie_id>")
def movie_detail(movie_id: str):
    movie = store.get_movie(movie_id)
    if not movie:
        return render_template("index.html", error_banner="Movie not found."), 404
    return render_template("movie_detail.html", movie=movie)


@app.route("/shows/<show_id>/book")
def booking_page(show_id: str):
    show = store.get_show(show_id)
    if not show:
        return render_template("index.html", error_banner="Showtime not found."), 404
    movie = store.get_movie(show["movie_id"])
    theatre = store.get_theatre(show["theatre_id"])
    return render_template("booking.html", show=show, movie=movie, theatre=theatre)


@app.route("/bookings")
def bookings_page():
    if not get_current_user():
        return redirect(url_for("auth_page", next="/bookings"))
    return render_template("bookings.html")


@app.route("/auth")
def auth_page():
    if get_current_user():
        next_url = request.args.get("next", "/")
        if not next_url.startswith("/") or next_url.startswith("//"):
            next_url = "/"
        return redirect(next_url)
    return render_template("auth.html")


@app.route("/profile")
def profile_page():
    if not get_current_user():
        return redirect(url_for("auth_page", next="/profile"))
    return render_template("profile.html")


@app.route("/admin")
def admin_page():
    user = get_current_user()
    if not user:
        return redirect(url_for("auth_page", next="/admin"))
    if user.get("role") != "admin":
        return redirect(url_for("index"))
    return render_template("admin.html")


# ---------------------------------------------------------------------------
# Health & Configuration API
# ---------------------------------------------------------------------------
@app.route("/api/health")
def api_health():
    return jsonify(
        {
            "status": "ok",
            "app": "Movie Magic: Smart Movie Ticket Booking System",
            "mode": ACTIVE_MODE,
            "database": "Amazon DynamoDB" if ACTIVE_MODE == "aws" else "Local JSON Demo Store",
            "notifications": "Amazon SNS" if notifier.mode == "aws" else "Simulated SNS (Local)",
            "aws_region": AWS_REGION,
            "tables": TABLE_NAMES if ACTIVE_MODE == "aws" else None,
            "sns_topic_configured": bool(SNS_TOPIC_ARN),
            "timestamp": utc_now_iso(),
        }
    )


@app.route("/api/city", methods=["POST"])
def api_set_city():
    payload = request.get_json(silent=True) or {}
    city = str(payload.get("city", "All Cities")).strip() or "All Cities"
    session["selected_city"] = city
    return jsonify({"city": city})


# ---------------------------------------------------------------------------
# Authentication & Profile APIs
# ---------------------------------------------------------------------------
@app.route("/api/auth/register", methods=["POST"])
def api_register():
    payload = request.get_json(silent=True) or {}
    name = str(payload.get("name", "")).strip()
    email = str(payload.get("email", "")).strip().lower()
    password = str(payload.get("password", ""))
    phone = str(payload.get("phone", "")).strip()
    city = str(payload.get("city", "Mumbai")).strip() or "Mumbai"
    subscribe_sns = bool(payload.get("sns_subscribed", True))

    if len(name) < 2:
        return jsonify({"error": "Please enter your full name (at least 2 characters)."}), 400
    if not is_valid_email(email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters long."}), 400

    user = {
        "user_id": f"USR-{uuid.uuid4().hex[:8].upper()}",
        "email": email,
        "name": name,
        "phone": phone,
        "city": city,
        "role": "customer",
        "sns_subscribed": subscribe_sns,
        "password_hash": generate_password_hash(password),
        "created_at": utc_now_iso(),
    }

    try:
        created = store.create_user(user)
    except (BotoCoreError, ClientError) as exc:
        logger.error("DynamoDB error during register: %s", exc)
        return jsonify({"error": "Database service error while creating account."}), 503

    if not created:
        return jsonify({"error": "An account with this email already exists."}), 409

    session["user_email"] = email
    session["selected_city"] = city

    sns_result = notifier.send(
        event_type="USER_REGISTERED",
        recipient_email=email,
        subject="Welcome to Movie Magic!",
        message=(
            f"Hi {name},\n\n"
            "Welcome to Movie Magic: Smart Movie Ticket Booking System!\n"
            f"Your preferred city is set to {city}. You can now browse shows, pick seats, "
            "and receive instant e-ticket confirmations.\n\n"
            "Enjoy the show!\nMovie Magic Team"
        ),
    )

    if subscribe_sns:
        notifier.subscribe_email(email)

    return jsonify(
        {
            "message": "Account created successfully!",
            "user": sanitize_user(user),
            "notification": sns_result,
        }
    ), 201


@app.route("/api/auth/login", methods=["POST"])
def api_login():
    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email", "")).strip().lower()
    password = str(payload.get("password", ""))

    if not is_valid_email(email) or not password:
        return jsonify({"error": "Please enter a valid email and password."}), 400

    try:
        user = store.get_user(email)
    except (BotoCoreError, ClientError) as exc:
        logger.error("DynamoDB error during login: %s", exc)
        return jsonify({"error": "Database service error during sign in."}), 503

    if not user or not check_password_hash(user.get("password_hash", ""), password):
        return jsonify({"error": "Invalid email or password."}), 401

    session["user_email"] = email
    if user.get("city"):
        session["selected_city"] = user["city"]

    return jsonify({"message": f"Welcome back, {user['name']}!", "user": sanitize_user(user)})


@app.route("/api/auth/logout", methods=["POST"])
def api_logout():
    session.pop("user_email", None)
    return jsonify({"message": "Signed out successfully."})


@app.route("/api/auth/me", methods=["GET"])
def api_me():
    user = get_current_user()
    if not user:
        return jsonify({"authenticated": False, "user": None})
    return jsonify({"authenticated": True, "user": user})


@app.route("/api/profile", methods=["PUT"])
@login_required_api
def api_update_profile(user):
    payload = request.get_json(silent=True) or {}
    name = str(payload.get("name", user["name"])).strip()
    phone = str(payload.get("phone", user["phone"])).strip()
    city = str(payload.get("city", user["city"])).strip() or user["city"]
    sns_subscribed = bool(payload.get("sns_subscribed", user["sns_subscribed"]))

    if len(name) < 2:
        return jsonify({"error": "Name must be at least 2 characters."}), 400

    updates = {
        "name": name,
        "phone": phone,
        "city": city,
        "sns_subscribed": sns_subscribed,
        "updated_at": utc_now_iso(),
    }
    try:
        updated = store.update_user(user["email"], updates)
    except (BotoCoreError, ClientError) as exc:
        logger.error("DynamoDB error updating profile: %s", exc)
        return jsonify({"error": "Failed to update profile."}), 503

    session["selected_city"] = city
    sub_msg = None
    if sns_subscribed and not user.get("sns_subscribed"):
        sub_msg = notifier.subscribe_email(user["email"])

    return jsonify(
        {
            "message": "Profile updated successfully.",
            "user": sanitize_user(updated),
            "subscription": sub_msg,
        }
    )


@app.route("/api/notifications/subscribe", methods=["POST"])
def api_subscribe_sns():
    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email", "")).strip().lower()
    if not is_valid_email(email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    result = notifier.subscribe_email(email)
    status_code = 200 if result.get("ok") else 502
    return jsonify(result), status_code


# ---------------------------------------------------------------------------
# Movies, Theatres & Shows APIs
# ---------------------------------------------------------------------------
@app.route("/api/movies", methods=["GET"])
def api_list_movies():
    q = str(request.args.get("q", "")).strip().lower()
    genre = str(request.args.get("genre", "")).strip().lower()
    language = str(request.args.get("language", "")).strip().lower()
    fmt = str(request.args.get("format", "")).strip().lower()
    city = str(request.args.get("city", "")).strip()
    status = str(request.args.get("status", "")).strip().lower()

    try:
        movies = store.list_movies()
        shows = store.list_shows()
    except (BotoCoreError, ClientError) as exc:
        logger.error("Failed loading movies: %s", exc)
        return jsonify({"error": "Unable to load movies from database."}), 503

    city_movie_ids = None
    if city and city.lower() != "all cities":
        city_movie_ids = {
            s["movie_id"]
            for s in shows
            if s.get("city", "").lower() == city.lower() and s.get("show_date", "") >= today_iso(0)
        }

    # Attach show count & lowest price per movie
    show_stats: Dict[str, Dict[str, Any]] = {}
    for s in shows:
        if s.get("show_date", "") < today_iso(0):
            continue
        if city and city.lower() != "all cities" and s.get("city", "").lower() != city.lower():
            continue
        mid = s["movie_id"]
        min_price = min(safe_float(v, 9999) for v in (s.get("prices") or {"regular": 200}).values())
        st = show_stats.setdefault(mid, {"show_count": 0, "min_price": min_price, "cities": set()})
        st["show_count"] += 1
        st["min_price"] = min(st["min_price"], min_price)
        st["cities"].add(s.get("city", ""))

    results = []
    for m in movies:
        if status and m.get("status", "").lower() != status:
            continue
        if q:
            haystack = " ".join(
                [
                    m.get("title", ""),
                    m.get("genre", ""),
                    m.get("language", ""),
                    m.get("director", ""),
                    " ".join(m.get("cast", [])),
                ]
            ).lower()
            if q not in haystack:
                continue
        if genre and genre != "all" and m.get("genre", "").lower() != genre:
            continue
        if language and language != "all" and m.get("language", "").lower() != language:
            continue
        if fmt and fmt != "all" and fmt not in [f.lower() for f in m.get("formats", [])]:
            continue
        if city_movie_ids is not None and m.get("status") == "now_showing" and m["movie_id"] not in city_movie_ids:
            continue

        enriched = copy.deepcopy(m)
        st = show_stats.get(m["movie_id"])
        enriched["show_count"] = st["show_count"] if st else 0
        enriched["min_price"] = int(st["min_price"]) if st else None
        enriched["available_cities"] = sorted(c for c in (st["cities"] if st else set()) if c)
        results.append(enriched)

    results.sort(key=lambda x: (not x.get("featured", False), -safe_float(x.get("rating", 0)), x.get("title", "")))
    return jsonify({"movies": results, "count": len(results)})


@app.route("/api/movies/<movie_id>", methods=["GET"])
def api_get_movie(movie_id: str):
    try:
        movie = store.get_movie(movie_id)
    except (BotoCoreError, ClientError) as exc:
        logger.error("Failed reading movie %s: %s", movie_id, exc)
        return jsonify({"error": "Database error reading movie."}), 503

    if not movie:
        return jsonify({"error": "Movie not found."}), 404
    return jsonify({"movie": movie})


@app.route("/api/theatres", methods=["GET"])
def api_list_theatres():
    city = str(request.args.get("city", "")).strip()
    try:
        theatres = store.list_theatres()
    except (BotoCoreError, ClientError) as exc:
        logger.error("Failed reading theatres: %s", exc)
        return jsonify({"error": "Database error reading theatres."}), 503
    if city and city.lower() != "all cities":
        theatres = [t for t in theatres if t.get("city", "").lower() == city.lower()]
    theatres.sort(key=lambda t: (t.get("city", ""), t.get("name", "")))
    return jsonify({"theatres": theatres})


@app.route("/api/movies/<movie_id>/shows", methods=["GET"])
def api_movie_shows(movie_id: str):
    city = str(request.args.get("city", "")).strip()
    date_filter = str(request.args.get("date", "")).strip()
    fmt = str(request.args.get("format", "")).strip().lower()

    try:
        movie = store.get_movie(movie_id)
        if not movie:
            return jsonify({"error": "Movie not found."}), 404
        all_shows = [s for s in store.list_shows() if s.get("movie_id") == movie_id]
        theatres_map = {t["theatre_id"]: t for t in store.list_theatres()}
    except (BotoCoreError, ClientError) as exc:
        logger.error("Failed reading shows for %s: %s", movie_id, exc)
        return jsonify({"error": "Database error reading shows."}), 503

    available_dates = sorted({s.get("show_date", "") for s in all_shows if s.get("show_date", "") >= today_iso(0)})
    available_cities = sorted({s.get("city", "") for s in all_shows if s.get("city")})

    filtered = []
    for s in all_shows:
        if s.get("show_date", "") < today_iso(0):
            continue
        if city and city.lower() != "all cities" and s.get("city", "").lower() != city.lower():
            continue
        if date_filter and s.get("show_date") != date_filter:
            continue
        if fmt and fmt != "all" and s.get("format", "").lower() != fmt:
            continue
        item = copy.deepcopy(s)
        item.update(compute_show_occupancy(s))
        t = theatres_map.get(s.get("theatre_id"))
        if t:
            item["theatre_address"] = t.get("address", "")
            item["amenities"] = t.get("amenities", [])
        filtered.append(item)

    filtered.sort(key=lambda x: (x.get("show_date", ""), x.get("city", ""), x.get("theatre_name", ""), x.get("show_time", "")))

    # Group by theatre for clean UI rendering
    grouped: Dict[str, Dict[str, Any]] = {}
    for s in filtered:
        tid = s["theatre_id"]
        if tid not in grouped:
            grouped[tid] = {
                "theatre_id": tid,
                "theatre_name": s["theatre_name"],
                "city": s["city"],
                "address": s.get("theatre_address", ""),
                "amenities": s.get("amenities", []),
                "shows": [],
            }
        grouped[tid]["shows"].append(s)

    return jsonify(
        {
            "movie": movie,
            "available_dates": available_dates,
            "available_cities": available_cities,
            "theatres": list(grouped.values()),
            "total_shows": len(filtered),
        }
    )


@app.route("/api/shows/<show_id>", methods=["GET"])
def api_get_show(show_id: str):
    try:
        show = store.get_show(show_id)
        if not show:
            return jsonify({"error": "Show not found."}), 404
        movie = store.get_movie(show["movie_id"])
        theatre = store.get_theatre(show["theatre_id"])
    except (BotoCoreError, ClientError) as exc:
        logger.error("Failed reading show %s: %s", show_id, exc)
        return jsonify({"error": "Database error reading show details."}), 503

    data = copy.deepcopy(show)
    data.update(compute_show_occupancy(show))
    data["convenience_fee_rate"] = CONVENIENCE_FEE_RATE
    data["max_seats_per_booking"] = MAX_SEATS_PER_BOOKING
    return jsonify({"show": data, "movie": movie, "theatre": theatre})


# ---------------------------------------------------------------------------
# Booking & Promo APIs (Full CRUD + Atomic Seat Lock + SNS Confirmation)
# ---------------------------------------------------------------------------
@app.route("/api/promos/validate", methods=["POST"])
def api_validate_promo():
    payload = request.get_json(silent=True) or {}
    show_id = str(payload.get("show_id", "")).strip()
    seats = [str(s).strip().upper() for s in payload.get("seats", []) if str(s).strip()]
    code = str(payload.get("promo_code", "")).strip().upper()

    if not show_id or not seats:
        return jsonify({"error": "Select seats before applying a promo code."}), 400
    show = store.get_show(show_id)
    if not show:
        return jsonify({"error": "Show not found."}), 404
    catalog = generate_seat_catalog(show.get("seat_layout"))
    if any(s not in catalog for s in seats):
        return jsonify({"error": "Invalid seats provided."}), 400

    breakdown, subtotal, fee, discount, total, applied, note = calculate_booking_pricing(show, seats, code)
    if code and not applied:
        return jsonify({"valid": False, "error": note, "subtotal": subtotal, "convenience_fee": fee, "discount": 0, "total_amount": total}), 400
    return jsonify(
        {
            "valid": bool(applied),
            "promo_code": applied,
            "message": note,
            "seat_breakdown": breakdown,
            "subtotal": subtotal,
            "convenience_fee": fee,
            "discount": discount,
            "total_amount": total,
        }
    )


@app.route("/api/bookings", methods=["POST"])
@login_required_api
def api_create_booking(user):
    payload = request.get_json(silent=True) or {}
    show_id = str(payload.get("show_id", "")).strip()
    raw_seats = payload.get("seats", [])
    promo_code = str(payload.get("promo_code", "")).strip().upper()
    payment_method = str(payload.get("payment_method", "UPI")).strip() or "UPI"

    if not show_id:
        return jsonify({"error": "Show ID is required."}), 400
    if not isinstance(raw_seats, list) or not raw_seats:
        return jsonify({"error": "Please select at least 1 seat."}), 400

    seats = sorted({str(s).strip().upper() for s in raw_seats if str(s).strip()})
    if len(seats) > MAX_SEATS_PER_BOOKING:
        return jsonify({"error": f"You can book a maximum of {MAX_SEATS_PER_BOOKING} seats per transaction."}), 400

    if payment_method not in ("UPI", "Credit / Debit Card", "Net Banking", "Movie Magic Wallet"):
        payment_method = "UPI"

    try:
        show = store.get_show(show_id)
        if not show:
            return jsonify({"error": "Show not found."}), 404
        movie = store.get_movie(show["movie_id"])
    except (BotoCoreError, ClientError) as exc:
        logger.error("Database error fetching show for booking: %s", exc)
        return jsonify({"error": "Unable to verify show availability."}), 503

    catalog = generate_seat_catalog(show.get("seat_layout"))
    invalid_seats = [s for s in seats if s not in catalog]
    if invalid_seats:
        return jsonify({"error": f"Invalid seat IDs: {', '.join(invalid_seats)}"}), 400

    breakdown, subtotal, convenience_fee, discount, total_amount, promo_applied, promo_note = (
        calculate_booking_pricing(show, seats, promo_code)
    )

    try:
        reserved, msg, _updated_show = store.reserve_seats(show_id, seats)
    except (BotoCoreError, ClientError) as exc:
        logger.error("Failed reserving seats in DB: %s", exc)
        return jsonify({"error": "Seat lock failed due to a database error. Please try again."}), 503

    if not reserved:
        return jsonify({"error": msg}), 409

    booking_id = f"MM-{dt.date.today().year}-{uuid.uuid4().hex[:6].upper()}"
    payment_ref = f"PAY-{uuid.uuid4().hex[:8].upper()}"
    now = utc_now_iso()

    movie_title = movie.get("title", "Movie") if movie else "Movie"
    movie_poster = movie.get("poster_url", "") if movie else ""

    sns_subject = f"Movie Magic Ticket Confirmed • {movie_title} ({booking_id})"
    sns_message = (
        f"Hi {user['name']},\n\n"
        f"Your Movie Magic booking is CONFIRMED!\n"
        f"-------------------------------------\n"
        f"Booking ID : {booking_id}\n"
        f"Movie      : {movie_title} ({show.get('format', '2D')}, {show.get('language', '')})\n"
        f"Theatre    : {show.get('theatre_name', '')}, {show.get('city', '')}\n"
        f"Screen     : {show.get('screen_name', '')}\n"
        f"Showtime   : {show.get('show_date', '')} at {show.get('show_time', '')}\n"
        f"Seats      : {', '.join(seats)}\n"
        f"Total Paid : ₹{int(total_amount) if total_amount == int(total_amount) else total_amount} ({payment_method})\n"
        f"Payment Ref: {payment_ref}\n"
        f"-------------------------------------\n"
        "Please arrive 15 minutes before showtime and present your e-ticket QR at the entrance.\n"
        "Thank you for booking with Movie Magic!"
    )

    notification = notifier.send(
        event_type="BOOKING_CONFIRMED",
        recipient_email=user["email"],
        subject=sns_subject,
        message=sns_message,
        booking_id=booking_id,
    )

    booking = {
        "booking_id": booking_id,
        "user_email": user["email"],
        "user_name": user["name"],
        "show_id": show_id,
        "movie_id": show["movie_id"],
        "movie_title": movie_title,
        "movie_poster": movie_poster,
        "theatre_id": show["theatre_id"],
        "theatre_name": show["theatre_name"],
        "city": show["city"],
        "screen_name": show["screen_name"],
        "show_date": show["show_date"],
        "show_time": show["show_time"],
        "format": show["format"],
        "language": show["language"],
        "seats": seats,
        "seat_breakdown": breakdown,
        "subtotal": subtotal,
        "convenience_fee": convenience_fee,
        "discount": discount,
        "promo_code": promo_applied,
        "total_amount": total_amount,
        "status": "CONFIRMED",
        "payment_method": payment_method,
        "payment_ref": payment_ref,
        "sns_message_id": notification["sns_message_id"],
        "sns_channel": notification["channel"],
        "created_at": now,
        "updated_at": now,
    }

    try:
        store.save_booking(booking)
    except Exception as exc:
        logger.error("Failed saving booking %s after reserving seats; rolling back seats: %s", booking_id, exc)
        store.release_seats(show_id, seats)
        return jsonify({"error": "Booking could not be saved; seats were released. Please try again."}), 500

    return jsonify(
        {
            "message": "Booking confirmed! Your e-ticket is ready.",
            "booking": booking,
            "notification": notification,
            "promo_note": promo_note,
        }
    ), 201


@app.route("/api/bookings", methods=["GET"])
@login_required_api
def api_list_my_bookings(user):
    try:
        bookings = store.list_bookings(user_email=user["email"])
    except (BotoCoreError, ClientError) as exc:
        logger.error("Failed listing bookings: %s", exc)
        return jsonify({"error": "Unable to retrieve bookings."}), 503
    return jsonify({"bookings": bookings, "count": len(bookings)})


@app.route("/api/bookings/<booking_id>", methods=["GET"])
@login_required_api
def api_get_booking(user, booking_id: str):
    booking = store.get_booking(booking_id)
    if not booking:
        return jsonify({"error": "Booking not found."}), 404
    if booking.get("user_email", "").lower() != user["email"].lower() and user.get("role") != "admin":
        return jsonify({"error": "You do not have permission to view this booking."}), 403
    return jsonify({"booking": booking})


@app.route("/api/bookings/<booking_id>/cancel", methods=["POST"])
@login_required_api
def api_cancel_booking(user, booking_id: str):
    try:
        booking = store.get_booking(booking_id)
    except (BotoCoreError, ClientError) as exc:
        logger.error("Failed loading booking for cancel: %s", exc)
        return jsonify({"error": "Unable to access booking record."}), 503

    if not booking:
        return jsonify({"error": "Booking not found."}), 404
    if booking.get("user_email", "").lower() != user["email"].lower() and user.get("role") != "admin":
        return jsonify({"error": "You do not have permission to cancel this booking."}), 403
    if booking.get("status") == "CANCELLED":
        return jsonify({"error": "This booking is already cancelled."}), 400

    # Release seats back to show inventory
    try:
        store.release_seats(booking["show_id"], booking.get("seats", []))
    except (BotoCoreError, ClientError) as exc:
        logger.error("Failed releasing seats during cancel %s: %s", booking_id, exc)
        return jsonify({"error": "Failed to release seats. Please try again."}), 503

    booking["status"] = "CANCELLED"
    booking["cancelled_at"] = utc_now_iso()
    booking["updated_at"] = utc_now_iso()
    store.save_booking(booking)

    sns_notification = notifier.send(
        event_type="BOOKING_CANCELLED",
        recipient_email=booking["user_email"],
        subject=f"Movie Magic Booking Cancelled • {booking['movie_title']} ({booking_id})",
        message=(
            f"Hi {booking['user_name']},\n\n"
            f"Your Movie Magic booking {booking_id} has been CANCELLED.\n"
            f"Movie  : {booking['movie_title']}\n"
            f"Show   : {booking['show_date']} at {booking['show_time']} ({booking['theatre_name']})\n"
            f"Seats Released: {', '.join(booking.get('seats', []))}\n"
            f"Refund Amount : ₹{booking['total_amount']} (will reflect within 3-5 business days).\n\n"
            "Movie Magic Team"
        ),
        booking_id=booking_id,
    )

    return jsonify(
        {
            "message": f"Booking {booking_id} cancelled and seats released.",
            "booking": booking,
            "notification": sns_notification,
        }
    )


# ---------------------------------------------------------------------------
# Admin Operations APIs (Full CRUD for Movies, Shows, Bookings & Analytics)
# ---------------------------------------------------------------------------
@app.route("/api/admin/overview", methods=["GET"])
@admin_required_api
def api_admin_overview(_user):
    try:
        movies = store.list_movies()
        shows = store.list_shows()
        bookings = store.list_bookings()
        notifications = store.list_notifications()
        theatres = store.list_theatres()
        users = store.list_users()
    except (BotoCoreError, ClientError) as exc:
        logger.error("Failed loading admin overview: %s", exc)
        return jsonify({"error": "Unable to fetch dashboard analytics."}), 503

    confirmed_bookings = [b for b in bookings if b.get("status") == "CONFIRMED"]
    total_revenue = round(sum(safe_float(b.get("total_amount", 0)) for b in confirmed_bookings), 2)
    tickets_sold = sum(len(b.get("seats", [])) for b in confirmed_bookings)

    total_cap = sum(int(s.get("total_seats", 58)) for s in shows)
    total_booked = sum(len(s.get("booked_seats", [])) for s in shows)
    avg_occupancy = round((total_booked / total_cap) * 100, 1) if total_cap else 0.0

    # Enrich shows with movie title & occupancy
    movie_map = {m["movie_id"]: m["title"] for m in movies}
    enriched_shows = []
    for s in shows:
        item = copy.deepcopy(s)
        item["movie_title"] = movie_map.get(s.get("movie_id"), s.get("movie_id"))
        item.update(compute_show_occupancy(s))
        enriched_shows.append(item)
    enriched_shows.sort(key=lambda x: (x.get("show_date", ""), x.get("city", ""), x.get("show_time", "")))

    return jsonify(
        {
            "stats": {
                "total_revenue": total_revenue,
                "confirmed_bookings": len(confirmed_bookings),
                "cancelled_bookings": len(bookings) - len(confirmed_bookings),
                "tickets_sold": tickets_sold,
                "total_movies": len(movies),
                "total_shows": len(shows),
                "total_theatres": len(theatres),
                "total_users": len(users),
                "avg_occupancy": avg_occupancy,
                "notifications_sent": len(notifications),
            },
            "movies": sorted(movies, key=lambda m: m.get("title", "")),
            "theatres": sorted(theatres, key=lambda t: (t.get("city", ""), t.get("name", ""))),
            "shows": enriched_shows,
            "bookings": bookings,
            "notifications": notifications,
        }
    )


@app.route("/api/admin/movies", methods=["POST"])
@admin_required_api
def api_admin_create_movie(_user):
    payload = request.get_json(silent=True) or {}
    title = str(payload.get("title", "")).strip()
    if len(title) < 2:
        return jsonify({"error": "Movie title is required."}), 400

    movie_id = f"MOV-{re.sub(r'[^A-Z0-9]', '', title.upper())[:8]}-{uuid.uuid4().hex[:3].upper()}"
    formats_raw = payload.get("formats", ["2D"])
    if isinstance(formats_raw, str):
        formats = [f.strip() for f in formats_raw.split(",") if f.strip()]
    else:
        formats = [str(f).strip() for f in formats_raw if str(f).strip()]
    cast_raw = payload.get("cast", [])
    if isinstance(cast_raw, str):
        cast = [c.strip() for c in cast_raw.split(",") if c.strip()]
    else:
        cast = [str(c).strip() for c in cast_raw if str(c).strip()]

    poster_url = str(payload.get("poster_url", "")).strip() or "/static/images/poster_solaris_drift.svg"

    movie = {
        "movie_id": movie_id,
        "title": title,
        "tagline": str(payload.get("tagline", "")).strip() or "Experience it on the big screen.",
        "genre": str(payload.get("genre", "Drama")).strip() or "Drama",
        "language": str(payload.get("language", "English")).strip() or "English",
        "duration_mins": max(30, safe_int(payload.get("duration_mins"), 120)),
        "rating": min(10.0, max(0.0, safe_float(payload.get("rating"), 8.0))),
        "votes": str(payload.get("votes", "New")).strip() or "New",
        "certificate": str(payload.get("certificate", "UA 13+")).strip() or "UA 13+",
        "release_date": str(payload.get("release_date", today_iso(0))).strip() or today_iso(0),
        "director": str(payload.get("director", "TBA")).strip() or "TBA",
        "cast": cast or ["Ensemble Cast"],
        "synopsis": str(payload.get("synopsis", "")).strip() or "A captivating theatrical release coming to Movie Magic screens.",
        "poster_url": poster_url,
        "banner_url": "/static/images/hero_cinema.svg",
        "trailer_url": str(payload.get("trailer_url", "https://www.youtube.com/results?search_query=movie+trailer")).strip(),
        "formats": formats or ["2D"],
        "status": str(payload.get("status", "now_showing")).strip() if payload.get("status") in ("now_showing", "coming_soon") else "now_showing",
        "featured": bool(payload.get("featured", False)),
        "created_at": utc_now_iso(),
    }
    store.save_movie(movie)
    return jsonify({"message": f"Movie '{title}' added successfully.", "movie": movie}), 201


@app.route("/api/admin/movies/<movie_id>", methods=["PUT"])
@admin_required_api
def api_admin_update_movie(_user, movie_id: str):
    existing = store.get_movie(movie_id)
    if not existing:
        return jsonify({"error": "Movie not found."}), 404
    payload = request.get_json(silent=True) or {}
    for field in ("title", "tagline", "genre", "language", "certificate", "release_date", "director", "synopsis", "poster_url", "trailer_url", "votes"):
        if field in payload and str(payload[field]).strip():
            existing[field] = str(payload[field]).strip()
    if "duration_mins" in payload:
        existing["duration_mins"] = max(30, safe_int(payload["duration_mins"], existing["duration_mins"]))
    if "rating" in payload:
        existing["rating"] = min(10.0, max(0.0, safe_float(payload["rating"], existing["rating"])))
    if "status" in payload and payload["status"] in ("now_showing", "coming_soon"):
        existing["status"] = payload["status"]
    if "featured" in payload:
        existing["featured"] = bool(payload["featured"])
    if "formats" in payload:
        val = payload["formats"]
        existing["formats"] = [f.strip() for f in val.split(",") if f.strip()] if isinstance(val, str) else [str(f).strip() for f in val if str(f).strip()]
    if "cast" in payload:
        val = payload["cast"]
        existing["cast"] = [c.strip() for c in val.split(",") if c.strip()] if isinstance(val, str) else [str(c).strip() for c in val if str(c).strip()]
    existing["updated_at"] = utc_now_iso()
    store.save_movie(existing)
    return jsonify({"message": f"Movie '{existing['title']}' updated.", "movie": existing})


@app.route("/api/admin/movies/<movie_id>", methods=["DELETE"])
@admin_required_api
def api_admin_delete_movie(_user, movie_id: str):
    if not store.delete_movie(movie_id):
        return jsonify({"error": "Movie not found."}), 404
    return jsonify({"message": "Movie and associated shows deleted."})


@app.route("/api/admin/shows", methods=["POST"])
@admin_required_api
def api_admin_create_show(_user):
    payload = request.get_json(silent=True) or {}
    movie_id = str(payload.get("movie_id", "")).strip()
    theatre_id = str(payload.get("theatre_id", "")).strip()
    show_date = str(payload.get("show_date", today_iso(0))).strip()
    show_time = str(payload.get("show_time", "07:00 PM")).strip()
    screen_name = str(payload.get("screen_name", "Screen 1 • Atmos")).strip()
    fmt = str(payload.get("format", "2D")).strip()
    lang = str(payload.get("language", "English")).strip()

    movie = store.get_movie(movie_id)
    if not movie:
        return jsonify({"error": "Selected movie does not exist."}), 400
    theatre = store.get_theatre(theatre_id)
    if not theatre:
        return jsonify({"error": "Selected theatre does not exist."}), 400

    regular = max(50, safe_int(payload.get("price_regular"), 220))
    prime = max(regular, safe_int(payload.get("price_prime"), 320))
    recliner = max(prime, safe_int(payload.get("price_recliner"), 480))

    layout = build_default_seat_layout()
    show_id = f"SHW-{show_date.replace('-', '')}-{uuid.uuid4().hex[:4].upper()}"
    show = {
        "show_id": show_id,
        "movie_id": movie_id,
        "theatre_id": theatre_id,
        "theatre_name": theatre["name"],
        "city": theatre["city"],
        "screen_name": screen_name,
        "show_date": show_date,
        "show_time": show_time,
        "format": fmt,
        "language": lang,
        "prices": {"regular": regular, "prime": prime, "recliner": recliner},
        "seat_layout": layout,
        "total_seats": sum(r["seats"] for r in layout),
        "booked_seats": [],
        "version": 1,
        "created_at": utc_now_iso(),
    }
    store.save_show(show)
    return jsonify({"message": f"Show {show_id} scheduled.", "show": show}), 201


@app.route("/api/admin/shows/<show_id>", methods=["DELETE"])
@admin_required_api
def api_admin_delete_show(_user, show_id: str):
    if not store.delete_show(show_id):
        return jsonify({"error": "Show not found."}), 404
    return jsonify({"message": f"Show {show_id} deleted."})


# ---------------------------------------------------------------------------
# Error Handlers
# ---------------------------------------------------------------------------
@app.errorhandler(404)
def handle_404(_err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "API endpoint not found."}), 404
    return render_template("index.html", error_banner="The page you requested could not be found."), 404


@app.errorhandler(500)
def handle_500(err):
    logger.exception("Unhandled server error: %s", err)
    if request.path.startswith("/api/"):
        return jsonify({"error": "Internal server error occurred."}), 500
    return render_template("index.html", error_banner="An unexpected server error occurred."), 500


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "5000"))
    debug = os.getenv("FLASK_DEBUG", "false").lower() == "true"
    logger.info("Starting Movie Magic on http://%s:%d [mode=%s, sns=%s]", host, port, ACTIVE_MODE, notifier.mode)
    app.run(host=host, port=port, debug=debug)
