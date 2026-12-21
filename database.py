import uuid
from supabase import create_client, Client
from config import SUPABASE_URL, SUPABASE_KEY

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)


def register_user(telegram_id: int, full_name: str):
    try:
        existing = supabase.table("profiles").select("id").eq("telegram_id", telegram_id).execute()
        if not existing.data:
            supabase.table("profiles").insert({
                "id": str(uuid.uuid4()),
                "telegram_id": telegram_id,
                "full_name": full_name,
                "role": "client",
            }).execute()
    except Exception as e:
        print(f"Не удалось записать профиль в profiles: {e}")


def get_services(category: str):
    res = (
        supabase.table("services")
        .select("*")
        .eq("category", category)
        .eq("is_active", True)
        .order("id")
        .execute()
    )
    return res.data


def get_service_by_id(service_id: int):
    res = supabase.table("services").select("*").eq("id", service_id).execute()
    return res.data[0] if res.data else None


def get_specialists(category: str):
    res = (
        supabase.table("specialists")
        .select("*")
        .eq("category", category)
        .order("id")
        .execute()
    )
    return res.data


def get_specialist_by_id(spec_id: int):
    res = supabase.table("specialists").select("*").eq("id", spec_id).execute()
    return res.data[0] if res.data else None


def find_specialists_for_service(service: dict, category: str) -> list[dict]:
    if service.get("specialist_id"):
        spec = get_specialist_by_id(int(service["specialist_id"]))
        if spec:
            return [spec]

    all_specs = get_specialists(category)
    if service.get("specialist_name"):
        exact = [sp for sp in all_specs if sp.get("full_name") == service["specialist_name"]]
        if exact:
            return exact

    service_text = f"{service.get('title', '')} {service.get('description', '')}".lower()
    keywords = [w for w in service_text.replace("-", " ").replace(",", " ").split() if len(w) >= 5]

    matched = []
    for sp in all_specs:
        spec_text = " ".join(
            str(sp.get(k, "")) for k in ("position", "specialization", "description", "bio")
        ).lower()
        if any(w[:5] in spec_text for w in keywords):
            matched.append(sp)

    return matched if matched else all_specs[:1]


def get_busy_slots(specialist_name: str, booking_date: str):
    res = (
        supabase.table("bookings")
        .select("booking_time")
        .eq("specialist_name", specialist_name)
        .eq("booking_date", booking_date)
        .neq("status", "cancelled")
        .execute()
    )
    return [row["booking_time"] for row in res.data]


def create_booking(
    telegram_id: int,
    client_name: str,
    client_phone: str,
    category: str,
    service_title: str,
    specialist_name: str,
    booking_date: str,
    booking_time: str,
    price: float,
    comment: str = "",
):
    res = supabase.table("bookings").insert({
        "telegram_id": telegram_id,
        "client_name": client_name,
        "client_phone": client_phone,
        "category": category,
        "service_title": service_title,
        "specialist_name": specialist_name,
        "booking_date": booking_date,
        "booking_time": booking_time,
        "price": price,
        "comment": comment,
        "status": "pending",
    }).execute()
    return res.data[0] if res.data else None


def get_user_bookings(telegram_id: int):
    res = (
        supabase.table("bookings")
        .select("*")
        .eq("telegram_id", telegram_id)
        .order("booking_date", desc=True)
        .execute()
    )
    return res.data


def get_pending_bookings():
    res = (
        supabase.table("bookings")
        .select("*")
        .eq("status", "pending")
        .order("id", desc=True)
        .execute()
    )
    return res.data


def update_booking_status(booking_id: int, status: str):
    res = supabase.table("bookings").update({"status": status}).eq("id", booking_id).execute()
    return res.data[0] if res.data else None
