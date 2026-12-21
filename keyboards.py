from datetime import datetime, timedelta
from aiogram.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
    WebAppInfo,
)

from config import TIME_SLOTS
from data import FACE_ZONES, BODY_ZONES, SYMPTOMS, CHECKLIST_ITEMS, CYCLE_PHASES

BASE_MAP_URL = "https://" + "aleswwei." + "github.io" + "/beauty_maps/"
FACE_MAP_URL = BASE_MAP_URL + "index.html?v=2"
BODY_MAP_URL = BASE_MAP_URL + "body.html?v=2"


def reply_main_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✨ Косметология"), KeyboardButton(text="💆‍♀️ Массаж")],
            [
                KeyboardButton(text="🗺 Карта лица", web_app=WebAppInfo(url=FACE_MAP_URL)),
                KeyboardButton(text="🧍‍♀️ Карта тела", web_app=WebAppInfo(url=BODY_MAP_URL)),
            ],
            [KeyboardButton(text="🌸 Календарь цикла и Wellness")],
            [KeyboardButton(text="📋 Мои записи"), KeyboardButton(text="💬 Связаться с менеджером")],
            [KeyboardButton(text="🔐 Панель менеджера"), KeyboardButton(text="🔄 Старт")],
        ],
        resize_keyboard=True,
        input_field_placeholder="Выберите раздел или карту...",
    )


def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✨ Косметология", callback_data="menu_cosmetology"),
            InlineKeyboardButton(text="💆‍♀️ Массаж", callback_data="menu_massage"),
        ],
        [InlineKeyboardButton(text="🌸 Календарь цикла и Wellness", callback_data="menu_wellness")],
        [InlineKeyboardButton(text="📋 Мои записи и отмена", callback_data="my_bookings")],
        [InlineKeyboardButton(text="💬 Связаться с менеджером", callback_data="contact_manager")],
        [InlineKeyboardButton(text="🔐 Вход для менеджера", callback_data="manager_login")],
    ])


def cosmetology_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📖 Каталог услуг", callback_data="cat_cosmetology")],
        [InlineKeyboardButton(text="👩‍⚕️ Записаться к мастеру", callback_data="bymaster_cosmetology")],
        [InlineKeyboardButton(text="🧪 Тест «Определить тип кожи»", callback_data="skin_test_start")],
        [
            InlineKeyboardButton(text="⏱ Таймер «Маска»", callback_data="mask_timer"),
            InlineKeyboardButton(text="✅ Чек-лист визита", callback_data="checklist"),
        ],
        [InlineKeyboardButton(text="📅 Записаться на процедуру", callback_data="book_cosmetology")],
        [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="main_menu")],
    ])


def massage_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📖 Каталог услуг", callback_data="cat_massage")],
        [InlineKeyboardButton(text="👩‍⚕️ Записаться к мастеру", callback_data="bymaster_massage")],
        [InlineKeyboardButton(text="🩺 Подбор массажа по симптомам", callback_data="symptom_menu")],
        [InlineKeyboardButton(text="📅 Записаться на массаж", callback_data="book_massage")],
        [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="main_menu")],
    ])


def checklist_text(checked: set) -> str:
    lines = ["✅ <b>Чек-лист подготовки к визиту к косметологу</b>\nНажимайте номера ниже, чтобы отметить пункты:\n"]
    for idx, item in enumerate(CHECKLIST_ITEMS, start=1):
        mark = "☑️" if (idx - 1) in checked else "⬜️"
        lines.append(f"{mark} <b>{idx}.</b> {item}")
    return "\n".join(lines)


def checklist_kb(checked: set) -> InlineKeyboardMarkup:
    buttons = []
    row = []
    for idx in range(len(CHECKLIST_ITEMS)):
        mark = "☑️" if idx in checked else "⬜️"
        row.append(InlineKeyboardButton(text=f"{mark} {idx + 1}", callback_data=f"chk_{idx}"))
        if len(row) == 4:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton(text="⬅️ Назад в Косметологию", callback_data="menu_cosmetology")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def face_map_kb() -> InlineKeyboardMarkup:
    buttons = [[InlineKeyboardButton(text=val[0], callback_data=f"fzone_{key}")] for key, val in FACE_ZONES.items()]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад в Косметологию", callback_data="menu_cosmetology")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def body_map_kb() -> InlineKeyboardMarkup:
    buttons = [[InlineKeyboardButton(text=val[0], callback_data=f"bzone_{key}")] for key, val in BODY_ZONES.items()]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад в Массаж", callback_data="menu_massage")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def intensity_kb(zone_key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🌿 Мягкая", callback_data=f"intens_{zone_key}_soft"),
            InlineKeyboardButton(text="⚖️ Средняя", callback_data=f"intens_{zone_key}_med"),
            InlineKeyboardButton(text="🔥 Глубокая", callback_data=f"intens_{zone_key}_deep"),
        ],
        [InlineKeyboardButton(text="📅 Записаться на массаж", callback_data="book_massage")],
        [InlineKeyboardButton(text="⬅️ К карте тела", callback_data="body_map")],
    ])


def symptoms_kb() -> InlineKeyboardMarkup:
    buttons = [[InlineKeyboardButton(text=val[0], callback_data=f"symp_{key}")] for key, val in SYMPTOMS.items()]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад в Массаж", callback_data="menu_massage")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def timer_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="10 мин", callback_data="timer_600"),
            InlineKeyboardButton(text="12 мин", callback_data="timer_720"),
        ],
        [
            InlineKeyboardButton(text="15 мин", callback_data="timer_900"),
            InlineKeyboardButton(text="20 мин", callback_data="timer_1200"),
        ],
        [InlineKeyboardButton(text="⚡ Демо-режим (5 сек)", callback_data="timer_5")],
        [InlineKeyboardButton(text="⬅️ Назад в Косметологию", callback_data="menu_cosmetology")],
    ])


def wellness_kb() -> InlineKeyboardMarkup:
    buttons = [[InlineKeyboardButton(text=val[0], callback_data=f"phase_{key}")] for key, val in CYCLE_PHASES.items()]
    buttons.append([InlineKeyboardButton(text="💓 Калькулятор самочувствия", callback_data="wellness_calc")])
    buttons.append([InlineKeyboardButton(text="⬅️ В главное меню", callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def wellness_calc_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="😴 Усталость и нехватка сил", callback_data="wcalc_tired")],
        [InlineKeyboardButton(text="🤯 Стресс и напряжение", callback_data="wcalc_stress")],
        [InlineKeyboardButton(text="✨ Бодрость, хочу преображения", callback_data="wcalc_energy")],
        [InlineKeyboardButton(text="⬅️ Назад в Wellness", callback_data="menu_wellness")],
    ])


def dates_kb(category: str = "cosmetology") -> InlineKeyboardMarkup:
    buttons = []
    row = []
    today = datetime.now()
    for i in range(1, 31):
        d = today + timedelta(days=i)
        row.append(InlineKeyboardButton(text=d.strftime("%d.%m"), callback_data=f"bdate_{d.strftime('%Y-%m-%d')}"))
        if len(row) == 3:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton(text="❌ Отмена записи", callback_data=f"cancelbook_{category}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def slots_kb(busy_slots: list, category: str = "cosmetology") -> InlineKeyboardMarkup:
    buttons = []
    row = []
    for slot in TIME_SLOTS:
        if slot in busy_slots:
            row.append(InlineKeyboardButton(text=f"🚫 {slot}", callback_data="slot_busy"))
        else:
            row.append(InlineKeyboardButton(text=f"✅ {slot}", callback_data=f"bslot_{slot}"))
        if len(row) == 3:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton(text="❌ Отмена записи", callback_data=f"cancelbook_{category}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)
