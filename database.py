import re
from supabase import create_client, Client
from config import SUPABASE_URL, SUPABASE_KEY

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

def _digits_tail(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    return digits[-9:] if len(digits) >= 9 else ""

def register_user(telegram_id: int, full_name: str):
    try:
        supabase.table("profiles").select("id").eq("telegram_id", telegram_id).execute()
    except Exception as e:
        print(f"Не удалось проверить профиль в profiles: {e}")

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

def _resolve_specialist_id(specialist_name: str) -> int | None:
    res = supabase.table("specialists").select("id").eq("full_name", specialist_name).execute()
    return res.data[0]["id"] if res.data else None

def _resolve_service_id(service_title: str) -> int | None:
    res = supabase.table("services").select("id").eq("title", service_title).execute()
    return res.data[0]["id"] if res.data else None

def _format_appointment_for_bot(row: dict, services_map: dict, specs_map: dict) -> dict:
    srv = services_map.get(row.get("service_id"), {})
    sp = specs_map.get(row.get("specialist_id"), {})
    return {
        "id": row["id"],
        "telegram_id": row.get("telegram_id"),
        "client_name": row.get("client_name", "Клиент"),
        "client_phone": row.get("client_phone", ""),
        "category": row.get("category", "massage"),
        "service_title": srv.get("title") or ("Процедура массажа" if row.get("category") == "massage" else "Процедура косметологии"),
        "specialist_name": sp.get("full_name") or "Специалист студии",
        "booking_date": row.get("appointment_date", ""),
        "booking_time": row.get("appointment_time", ""),
        "price": srv.get("price", 0),
        "comment": row.get("comment") or "",
        "status": row.get("status", "pending"),
    }

def _load_maps():
    srvs = supabase.table("services").select("id, title, price").execute().data or []
    specs = supabase.table("specialists").select("id, full_name").execute().data or []
    return {s["id"]: s for s in srvs}, {sp["id"]: sp for sp in specs}

def get_busy_slots(specialist_name: str, booking_date: str):
    spec_id = _resolve_specialist_id(specialist_name)
    if not spec_id:
        return []
    res = (
        supabase.table("appointments")
        .select("appointment_time")
        .eq("specialist_id", spec_id)
        .eq("appointment_date", booking_date)
        .neq("status", "cancelled")
        .execute()
    )
    return [row["appointment_time"] for row in res.data]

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
    srv_id = _resolve_service_id(service_title)
    spec_id = _resolve_specialist_id(specialist_name)
    res = supabase.table("appointments").insert({
        "telegram_id": telegram_id,
        "client_name": client_name,
        "client_phone": client_phone,
        "category": category,
        "service_id": srv_id,
        "specialist_id": spec_id,
        "appointment_date": booking_date,
        "appointment_time": booking_time,
        "comment": comment or None,
        "status": "pending",
    }).execute()
    try:
        supabase.table("profiles").update({"phone": client_phone}).eq("telegram_id", telegram_id).execute()
    except Exception:
        pass
    if not res.data:
        return None
    s_map, sp_map = _load_maps()
    return _format_appointment_for_bot(res.data[0], s_map, sp_map)

def get_user_bookings(telegram_id: int, phone: str = ""):
    res = (
        supabase.table("appointments")
        .select("*")
        .order("appointment_date", desc=True)
        .execute()
    )
    rows = res.data or []
    tails = set()
    if phone:
        t = _digits_tail(phone)
        if t:
            tails.add(t)
    try:
        prof = supabase.table("profiles").select("phone").eq("telegram_id", telegram_id).execute()
        for p in (prof.data or []):
            t = _digits_tail(p.get("phone", ""))
            if t:
                tails.add(t)
    except Exception:
        pass
    for r in rows:
        if r.get("telegram_id") == telegram_id:
            t = _digits_tail(r.get("client_phone", ""))
            if t:
                tails.add(t)
    matched = [
        r for r in rows
        if r.get("telegram_id") == telegram_id
        or (_digits_tail(r.get("client_phone", "")) in tails and tails)
    ]
    s_map, sp_map = _load_maps()
    return [_format_appointment_for_bot(r, s_map, sp_map) for r in matched]

def get_pending_bookings():
    res = (
        supabase.table("appointments")
        .select("*")
        .eq("status", "pending")
        .order("id", desc=True)
        .execute()
    )
    s_map, sp_map = _load_maps()
    return [_format_appointment_for_bot(r, s_map, sp_map) for r in (res.data or [])]

def update_booking_status(booking_id: int, status: str):
    res = supabase.table("appointments").update({"status": status}).eq("id", booking_id).execute()
    if not res.data:
        return None
    s_map, sp_map = _load_maps()
    return _format_appointment_for_bot(res.data[0], s_map, sp_map)
