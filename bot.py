import asyncio
import logging
import os
import re
import httpx
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    BufferedInputFile,
    FSInputFile,
    ForceReply,
)

from config import BOT_TOKEN, MANAGER_PASSWORD
import database as db
from data import (
    FACE_ZONES,
    BODY_ZONES,
    SKIN_QUESTIONS,
    SKIN_RESULTS,
    SYMPTOMS,
    CYCLE_PHASES,
    SERVICE_DETAILS_BY_KEYWORD,
    DEFAULT_SERVICE_DETAILS,
    SITE_SERVICE_MEDIA,
    MASSAGE_FALLBACK_IMAGES,
    COSMO_FALLBACK_IMAGES,
    MASSAGE_SPECIALIST_PHOTOS,
    COSMETOLOGY_SPECIALIST_PHOTOS,
)
import keyboards as kb

logging.basicConfig(level=logging.INFO)
router = Router()

user_checklists: dict[int, set[int]] = {}
manager_chat_ids: set[int] = set()
client_phones: dict[int, str] = {}
client_questions: dict[int, str] = {}
support_threads: list[dict] = []
bot_screen_ids: dict[int, list[int]] = {}
service_more_ids: dict[tuple[int, int], list[int]] = {}
skin_test_msg_ids: dict[int, list[int]] = {}
booking_msg_ids: dict[int, list[int]] = {}

def track_booking_msg(chat_id: int, msg: Message | None) -> None:
    if msg is not None:
        booking_msg_ids.setdefault(chat_id, []).append(msg.message_id)

async def clear_booking_msgs(bot: Bot, chat_id: int) -> None:
    ids = booking_msg_ids.pop(chat_id, [])
    stack = bot_screen_ids.get(chat_id, [])
    for mid in ids:
        if mid in stack:
            stack.remove(mid)
        try:
            await bot.delete_message(chat_id=chat_id, message_id=mid)
        except Exception:
            pass

def normalize_phone(raw: str) -> str | None:
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits.startswith("80"):
        digits = "375" + digits[2:]
    if len(digits) == 12 and digits.startswith("375") and digits[3:5] in {"25", "29", "33", "44", "17"}:
        return f"+375 {digits[3:5]} {digits[5:8]}-{digits[8:10]}-{digits[10:12]}"
    return None

class BookingFSM(StatesGroup):
    choosing_service = State()
    choosing_specialist = State()
    choosing_date = State()
    choosing_time = State()
    entering_phone = State()

class ManagerFSM(StatesGroup):
    entering_password = State()
    entering_contact_phone = State()
    sending_question = State()
    replying_to_thread = State()
    confirming_with_reply = State()

def track_msg(chat_id: int, msg: Message | None) -> None:
    if msg is None:
        return
    stack = bot_screen_ids.setdefault(chat_id, [])
    if not stack or stack[-1] != msg.message_id:
        stack.append(msg.message_id)

async def pop_screen(bot: Bot, chat_id: int, current_msg: Message | None = None) -> None:
    stack = bot_screen_ids.setdefault(chat_id, [])
    target_id = current_msg.message_id if current_msg is not None else None
    if target_id is not None:
        if target_id in stack:
            stack.remove(target_id)
        try:
            await bot.delete_message(chat_id=chat_id, message_id=target_id)
        except Exception:
            pass
    elif stack:
        last_id = stack.pop()
        try:
            await bot.delete_message(chat_id=chat_id, message_id=last_id)
        except Exception:
            pass

async def clear_screens(bot: Bot, chat_id: int) -> None:
    ids = bot_screen_ids.pop(chat_id, [])
    for mid in ids:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=mid)
        except Exception:
            pass

async def replace_screen(
    bot: Bot,
    chat_id: int,
    text: str,
    markup: InlineKeyboardMarkup,
    current_msg: Message | None = None,
    keep_prev: bool = False,
    is_back: bool = False,
) -> Message:
    if is_back:
        await pop_screen(bot, chat_id, current_msg)
        if bot_screen_ids.get(chat_id):
            return current_msg
    elif current_msg is not None:
        track_msg(chat_id, current_msg)
    sent = await bot.send_message(
        chat_id=chat_id,
        text=text,
        reply_markup=markup,
        parse_mode="HTML",
    )
    track_msg(chat_id, sent)
    return sent

def _is_direct_image_url(url: object) -> bool:
    s = str(url or "").strip()
    return s.startswith(("http://", "https://")) and "/photo-" in s

def resolve_service_photo(service: dict) -> str:
    for key in ("image_url", "photo_url", "image"):
        val = service.get(key)
        if _is_direct_image_url(val):
            return str(val).strip()
    title = (service.get("title") or "").strip()
    if title in SITE_SERVICE_MEDIA:
        return SITE_SERVICE_MEDIA[title]["image"]
    for name, meta in SITE_SERVICE_MEDIA.items():
        if name.lower() in title.lower() or title.lower() in name.lower():
            return meta["image"]
    pool = MASSAGE_FALLBACK_IMAGES if service.get("category") == "massage" else COSMO_FALLBACK_IMAGES
    return pool[(int(service.get("id", 1)) - 1) % len(pool)]

async def send_smart_photo(
    bot: Bot,
    chat_id: int,
    photo_url: str,
    caption: str,
    markup: InlineKeyboardMarkup,
    local_filename: str | None = None,
    track: bool = True,
):
    if local_filename:
        local_path = os.path.join("images", local_filename)
        if os.path.exists(local_path):
            sent = await bot.send_photo(
                chat_id,
                photo=FSInputFile(local_path),
                caption=caption,
                reply_markup=markup,
                parse_mode="HTML",
            )
            if track:
                track_msg(chat_id, sent)
            return
    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=15.0,
            headers={"User-Agent": "Mozilla/5.0"},
        ) as client:
            resp = await client.get(photo_url)
            ctype = resp.headers.get("content-type", "")
            if resp.status_code == 200 and ctype.startswith("image/"):
                file = BufferedInputFile(resp.content, filename=local_filename or "photo.jpg")
                sent = await bot.send_photo(
                    chat_id,
                    photo=file,
                    caption=caption,
                    reply_markup=markup,
                    parse_mode="HTML",
                )
                if track:
                    track_msg(chat_id, sent)
                return
    except Exception:
        pass
    sent = await bot.send_message(chat_id, text=caption, reply_markup=markup, parse_mode="HTML")
    if track:
        track_msg(chat_id, sent)

async def send_service_view(
    bot: Bot,
    chat_id: int,
    service: dict,
    caption: str,
    markup: InlineKeyboardMarkup,
    track: bool = True,
):
    photo_url = resolve_service_photo(service)
    await send_smart_photo(
        bot,
        chat_id,
        photo_url,
        caption,
        markup,
        local_filename=f"service_{service['id']}.jpg",
        track=track,
    )

async def render_catalog_screen(
    bot: Bot,
    chat_id: int,
    category: str,
    header: str | None = None,
    current_msg: Message | None = None,
    is_back: bool = False,
) -> None:
    services = db.get_services(category)
    title = "Косметология" if category == "cosmetology" else "Массаж"
    buttons = [
        [InlineKeyboardButton(text=s["title"], callback_data=f"srvcard_{s['id']}")]
        for s in services
    ]
    buttons.append([InlineKeyboardButton(text="👩‍⚕️ Выбрать мастера", callback_data=f"bymaster_{category}")])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"menu_{category}")])
    text = header or f"📖 <b>Каталог процедур — {title}</b>\nНажмите на процедуру, чтобы открыть карточку:"
    await replace_screen(
        bot,
        chat_id,
        text,
        InlineKeyboardMarkup(inline_keyboard=buttons),
        current_msg=current_msg,
        is_back=is_back,
    )

@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await clear_screens(message.bot, message.chat.id)
    db.register_user(message.from_user.id, message.from_user.full_name)
    await message.answer(
        f"Добро пожаловать в <b>Beauty & Health Studio</b>, {message.from_user.first_name}! ✨",
        reply_markup=kb.reply_main_kb(),
        parse_mode="HTML",
    )
    menu_msg = await message.answer(
        "Выберите раздел ниже. Все записи синхронизируются с сайтом студии в реальном времени.",
        reply_markup=kb.main_menu_kb(),
    )
    track_msg(message.chat.id, menu_msg)

@router.message(F.text == "🔄 Старт")
async def reply_restart(message: Message, state: FSMContext):
    await cmd_start(message, state)

@router.message(F.web_app_data)
async def handle_map_click(message: Message, state: FSMContext):
    await state.clear()
    raw = (message.web_app_data.data or "").strip()
    if ":" not in raw:
        return
    map_type, zone_key = raw.split(":", 1)
    if map_type == "face" and zone_key in FACE_ZONES:
        name, desc = FACE_ZONES[zone_key]
        await state.update_data(booking_comment=f"Зона: {name}")
        buttons = [
            [InlineKeyboardButton(text="📅 Записаться на косметологию", callback_data="book_cosmetology")],
            [InlineKeyboardButton(text="⬅️ В раздел Косметология", callback_data="menu_cosmetology")],
        ]
        await replace_screen(
            message.bot,
            message.chat.id,
            f"✨ <b>Карта лица — зона: {name}</b>\n\n{desc}",
            InlineKeyboardMarkup(inline_keyboard=buttons),
            keep_prev=True,
        )
        return
    if map_type == "body" and zone_key in BODY_ZONES:
        name, desc = BODY_ZONES[zone_key]
        await state.update_data(booking_comment=f"Зона: {name}")
        await replace_screen(
            message.bot,
            message.chat.id,
            f"💆‍♀️ <b>Карта тела — зона: {name}</b>\n\n{desc}\n\nВыберите интенсивность массажа:",
            kb.intensity_kb(zone_key),
            keep_prev=True,
        )

@router.message(F.text == "✨ Косметология")
async def reply_cosmetology(message: Message, state: FSMContext):
    await state.clear()
    await replace_screen(
        message.bot,
        message.chat.id,
        "✨ <b>Раздел «Косметология»</b>\nВыберите услугу, пройдите диагностику кожи или запишитесь:",
        kb.cosmetology_menu_kb(),
    )

@router.message(F.text == "💆‍♀️ Массаж")
async def reply_massage(message: Message, state: FSMContext):
    await state.clear()
    await replace_screen(
        message.bot,
        message.chat.id,
        "💆‍♀️ <b>Раздел «Массаж»</b>\nВыберите процедуру, мастера или подбор по симптомам:",
        kb.massage_menu_kb(),
    )

@router.message(F.text == "🌸 Календарь цикла и Wellness")
async def reply_wellness(message: Message, state: FSMContext):
    await state.clear()
    await replace_screen(
        message.bot,
        message.chat.id,
        "🌸 <b>Календарь цикла и Wellness</b>\nВыберите фазу цикла или калькулятор самочувствия:",
        kb.wellness_kb(),
    )

@router.message(F.text == "📋 Мои записи")
async def reply_my_bookings(message: Message, state: FSMContext):
    await state.clear()
    phone = client_phones.get(message.from_user.id, "")
    bookings = db.get_user_bookings(message.from_user.id, phone)
    if not bookings:
        await replace_screen(
            message.bot,
            message.chat.id,
            "📋 У вас пока нет активных записей.",
            kb.main_menu_kb(),
        )
        return
    status_map = {
        "pending": "⏳ Ожидает",
        "confirmed": "✅ Подтверждена",
        "cancelled": "❌ Отменена",
        "completed": "🏁 Завершена",
    }
    text = "📋 <b>Ваши записи (бот + сайт):</b>\n\n"
    buttons = []
    for b in bookings[:8]:
        st = status_map.get(b["status"], b["status"])
        text += f"• <b>{b['booking_date']} {b['booking_time']}</b> — {b['service_title']} ({b['specialist_name']}) [{st}]\n"
        if b["status"] in ("pending", "confirmed"):
            buttons.append([
                InlineKeyboardButton(
                    text=f"❌ Отменить запись {b['booking_date']} {b['booking_time']}",
                    callback_data=f"ucancel_{b['id']}",
                )
            ])
    buttons.append([InlineKeyboardButton(text="⬅️ В главное меню", callback_data="main_menu")])
    await replace_screen(
        message.bot,
        message.chat.id,
        text,
        InlineKeyboardMarkup(inline_keyboard=buttons),
    )

@router.message(F.text == "💬 Связаться с менеджером")
async def reply_contact_manager(message: Message, state: FSMContext):
    saved_phone = client_phones.get(message.from_user.id)
    if not saved_phone:
        await state.set_state(ManagerFSM.entering_contact_phone)
        await replace_screen(
            message.bot,
            message.chat.id,
            "📱 <b>Связь с менеджером</b>\n\n"
            "Оставьте ваш номер телефона в формате <code>+375 (XX) XXX-XX-XX</code>\n"
            "(например, <code>+375 29 123-45-67</code>):",
            InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="❌ Отмена", callback_data="main_menu")]
            ]),
        )
        await message.bot.send_message(
            message.chat.id,
            "Формат: <code>+375 (XX) XXX-XX-XX</code>",
            reply_markup=ForceReply(input_field_placeholder="+375 (XX) XXX-XX-XX"),
            parse_mode="HTML",
        )
    else:
        await state.set_state(ManagerFSM.sending_question)
        await replace_screen(
            message.bot,
            message.chat.id,
            f"💬 <b>Переписка с менеджером</b>\nВаш телефон: <code>{saved_phone}</code>\n\n"
            "Напишите ваш вопрос в чат:",
            InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✏️ Изменить телефон", callback_data="change_contact_phone")],
                [InlineKeyboardButton(text="❌ Отмена", callback_data="main_menu")],
            ]),
        )

@router.message(F.text == "🔐 Панель менеджера")
async def reply_manager_login(message: Message, state: FSMContext):
    await state.set_state(ManagerFSM.entering_password)
    await replace_screen(
        message.bot,
        message.chat.id,
        "🔐 <b>Вход в панель менеджера</b>\nВведите пароль доступа:",
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="main_menu")]
        ]),
    )

@router.callback_query(F.data == "main_menu")
async def back_main_menu(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.answer()
    track_msg(callback.message.chat.id, callback.message)
    await clear_screens(callback.bot, callback.message.chat.id)
    sent = await callback.bot.send_message(
        chat_id=callback.message.chat.id,
        text="<b>Главное меню Beauty & Health Studio</b> ✨\nВыберите интересующий раздел:",
        reply_markup=kb.main_menu_kb(),
        parse_mode="HTML",
    )
    track_msg(callback.message.chat.id, sent)

@router.callback_query(F.data == "menu_cosmetology")
async def menu_cosmetology(callback: CallbackQuery):
    await callback.answer()
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        "✨ <b>Раздел «Косметология»</b>\nВыберите услугу, пройдите диагностику кожи или запишитесь:",
        kb.cosmetology_menu_kb(),
        current_msg=callback.message,
        is_back=True,
    )

@router.callback_query(F.data == "menu_massage")
async def menu_massage(callback: CallbackQuery):
    await callback.answer()
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        "💆‍♀️ <b>Раздел «Массаж»</b>\nВыберите процедуру, мастера или подбор по симптомам:",
        kb.massage_menu_kb(),
        current_msg=callback.message,
        is_back=True,
    )

@router.callback_query(F.data.startswith("cat_"))
async def show_catalog(callback: CallbackQuery):
    await callback.answer()
    category = callback.data.split("_")[1]
    await render_catalog_screen(
        callback.bot,
        callback.message.chat.id,
        category,
        current_msg=callback.message,
        is_back=True,
    )

@router.callback_query(F.data.startswith("srvcard_"))
async def show_service_card(callback: CallbackQuery):
    await callback.answer()
    chat_id = callback.message.chat.id
    srv_id = int(callback.data.split("_")[1])
    key = (chat_id, srv_id)
    more_ids = service_more_ids.pop(key, [])
    if more_ids:
        for mid in more_ids:
            if mid in bot_screen_ids.get(chat_id, []):
                bot_screen_ids[chat_id].remove(mid)
            try:
                await callback.bot.delete_message(chat_id=chat_id, message_id=mid)
            except Exception:
                pass
        if callback.message.message_id not in more_ids:
            await pop_screen(callback.bot, chat_id, callback.message)
        return
    body = callback.message.caption or callback.message.text or ""
    if "Как проходит сеанс:" in body:
        await pop_screen(callback.bot, chat_id, callback.message)
        return
    track_msg(chat_id, callback.message)
    srv = db.get_service_by_id(srv_id)
    caption = (
        f"<b>{srv['title']}</b>\n"
        f"{srv.get('description', '')}\n\n"
        f"<b>{srv['price']} BYN</b>   •   {srv.get('duration', '')}"
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Подробнее", callback_data=f"srvmore_{srv_id}"),
            InlineKeyboardButton(text="Записаться", callback_data=f"srvbook_{srv_id}"),
        ],
        [InlineKeyboardButton(text="⬅️ К списку процедур", callback_data=f"cat_{srv['category']}")],
    ])
    await send_service_view(callback.bot, chat_id, srv, caption, markup)

def get_service_details_blocks(service: dict) -> tuple[str, str, str, str]:
    default_care = "Соблюдайте спокойный режим в день визита и пейте достаточно чистой воды."
    custom_process = service.get("process") or service.get("details")
    custom_ind = service.get("indications")
    custom_contra = service.get("contraindications")
    custom_care = service.get("aftercare")
    if custom_process and custom_ind and custom_contra:
        return (
            str(custom_process),
            str(custom_ind),
            str(custom_contra),
            str(custom_care or default_care),
        )
    title = (service.get("title") or "").strip()
    site_meta = SITE_SERVICE_MEDIA.get(title)
    if site_meta:
        return (site_meta["steps"], site_meta["indications"], site_meta["contraindications"], default_care)
    title_lower = title.lower()
    blocks = DEFAULT_SERVICE_DETAILS
    for kw, item in SERVICE_DETAILS_BY_KEYWORD.items():
        if kw in title_lower:
            blocks = item
            break
    if len(blocks) == 4:
        return blocks
    return (blocks[0], blocks[1], blocks[2], default_care)

@router.callback_query(F.data.startswith("srvmore_"))
async def show_service_details(callback: CallbackQuery):
    await callback.answer()
    chat_id = callback.message.chat.id
    srv_id = int(callback.data.split("_")[1])
    track_msg(chat_id, callback.message)
    key = (chat_id, srv_id)
    for old_id in service_more_ids.pop(key, []):
        if old_id in bot_screen_ids.get(chat_id, []):
            bot_screen_ids[chat_id].remove(old_id)
        try:
            await callback.bot.delete_message(chat_id=chat_id, message_id=old_id)
        except Exception:
            pass
    srv = db.get_service_by_id(srv_id)
    specs = db.find_specialists_for_service(srv, srv["category"])
    spec_names = ", ".join(f"{sp['full_name']} ({sp['position']})" for sp in specs) or "подбирается при записи"
    prog_label = "Программа массажа" if srv["category"] == "massage" else "Программа ухода"
    process_text, indications_text, contra_text, care_text = get_service_details_blocks(srv)
    price = int(srv["price"]) if float(srv["price"]).is_integer() else srv["price"]
    full_text = (
        f"{prog_label} • {srv.get('duration', '')}\n"
        f"<b>{srv['title']}</b>\n\n"
        f"<b>Как проходит сеанс:</b> {process_text}\n\n"
        f"<b>Показания:</b> {indications_text}\n\n"
        f"<b>Противопоказания:</b> {contra_text}\n\n"
        f"<b>Подготовка и уход после:</b> {care_text}\n\n"
        f"<b>Специалист:</b> {spec_names}\n\n"
        f"<b>Стоимость:</b> {price} BYN"
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Записаться на сеанс →", callback_data=f"srvbook_{srv_id}")],
        [InlineKeyboardButton(text="⬅️ Назад к карточке", callback_data=f"srvcard_{srv_id}")],
    ])
    before_len = len(bot_screen_ids.get(chat_id, []))
    if len(full_text) <= 1000:
        await send_service_view(callback.bot, chat_id, srv, full_text, markup, track=True)
    else:
        await replace_screen(callback.bot, chat_id, full_text, markup, keep_prev=True)
    new_ids = bot_screen_ids.get(chat_id, [])[before_len:]
    if new_ids:
        service_more_ids[key] = list(new_ids)

@router.callback_query(F.data.startswith("bymaster_"))
async def choose_master_first(callback: CallbackQuery):
    await callback.answer()
    category = callback.data.split("_")[1]
    specs = db.get_specialists(category)
    buttons = [
        [InlineKeyboardButton(text=f"{sp['full_name']} ({sp['position']})", callback_data=f"mprocs_{category}_{sp['id']}")]
        for sp in specs
    ]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"menu_{category}")])
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        "👩‍⚕️ <b>Выберите специалиста</b> — покажем процедуры, на которых он специализируется:",
        InlineKeyboardMarkup(inline_keyboard=buttons),
        current_msg=callback.message,
        is_back=True,
    )

@router.callback_query(F.data.startswith("mprocs_"))
async def master_services_list(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    track_msg(callback.message.chat.id, callback.message)
    _, category, spec_id_str = callback.data.split("_")
    spec_id = int(spec_id_str)
    specs = db.get_specialists(category)
    spec = next((sp for sp in specs if sp["id"] == spec_id), db.get_specialist_by_id(spec_id))
    idx = next((i for i, sp in enumerate(specs) if sp["id"] == spec_id), 0)
    all_services = db.get_services(category)
    spec_services = [
        s for s in all_services
        if any(sp["id"] == spec["id"] for sp in db.find_specialists_for_service(s, category))
    ] or all_services
    await state.update_data(category=category, specialist_name=spec["full_name"])
    buttons = [
        [InlineKeyboardButton(text=f"{s['title']} ({s['price']} BYN)", callback_data=f"msrv_{spec['id']}_{s['id']}")]
        for s in spec_services
    ]
    buttons.append([InlineKeyboardButton(text="⬅️ К выбору мастера", callback_data=f"bymaster_{category}")])
    markup = InlineKeyboardMarkup(inline_keyboard=buttons)
    photos = MASSAGE_SPECIALIST_PHOTOS if category == "massage" else COSMETOLOGY_SPECIALIST_PHOTOS
    raw_spec_photo = spec.get("photo_url") or spec.get("image_url")
    photo_url = str(raw_spec_photo).strip() if _is_direct_image_url(raw_spec_photo) else photos[idx % len(photos)]
    caption = (
        f"👩‍⚕️ <b>{spec['full_name']}</b>\n"
        f"{spec['position']} • стаж {spec['experience']}\n\n"
        "Выберите профильную процедуру:"
    )
    await send_smart_photo(
        callback.bot,
        callback.message.chat.id,
        photo_url,
        caption,
        markup,
        local_filename=f"spec_{spec['id']}.jpg",
    )

@router.callback_query(F.data.startswith("msrv_"))
async def book_with_chosen_master(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    chat_id = callback.message.chat.id
    booking_msg_ids[chat_id] = []
    _, spec_id_str, srv_id_str = callback.data.split("_")
    spec = db.get_specialist_by_id(int(spec_id_str))
    srv = db.get_service_by_id(int(srv_id_str))
    category = srv["category"]
    await state.update_data(
        category=category,
        service_title=srv["title"],
        price=float(srv["price"]),
        specialist_name=spec["full_name"],
    )
    await state.set_state(BookingFSM.choosing_date)
    sent = await replace_screen(
        callback.bot,
        chat_id,
        f"Услуга: <b>{srv['title']}</b>\n"
        f"👩‍⚕️ Специалист: <b>{spec['full_name']}</b>\n\n"
        "📆 <b>Выберите дату визита:</b>",
        kb.dates_kb(category),
        current_msg=callback.message,
    )
    track_booking_msg(chat_id, sent)

@router.callback_query(F.data == "face_map")
async def show_face_map(callback: CallbackQuery):
    await callback.answer()
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        "🗺 <b>Интерактивная карта лица</b>\nВыберите зону:",
        kb.face_map_kb(),
        current_msg=callback.message,
        is_back=True,
    )

@router.callback_query(F.data.startswith("fzone_"))
async def face_zone_info(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    zone_key = callback.data.split("_")[1]
    name, desc = FACE_ZONES[zone_key]
    await state.update_data(booking_comment=f"Зона: {name}")
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 Записаться на косметологию", callback_data="book_cosmetology")],
        [InlineKeyboardButton(text="⬅️ Выбрать другую зону", callback_data="face_map")],
    ])
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        f"✨ <b>Зона: {name}</b>\n\n{desc}",
        markup,
        current_msg=callback.message,
        keep_prev=True,
    )

@router.callback_query(F.data == "body_map")
async def show_body_map(callback: CallbackQuery):
    await callback.answer()
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        "🧍‍♀️ <b>Интерактивная карта тела</b>\nВыберите беспокоящую зону:",
        kb.body_map_kb(),
        current_msg=callback.message,
        is_back=True,
    )

@router.callback_query(F.data.startswith("bzone_"))
async def body_zone_info(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    zone_key = callback.data.replace("bzone_", "")
    name, desc = BODY_ZONES[zone_key]
    await state.update_data(booking_comment=f"Зона: {name}")
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        f"💆‍♀️ <b>Зона: {name}</b>\n\n{desc}\n\nВыберите интенсивность:",
        kb.intensity_kb(zone_key),
        current_msg=callback.message,
        keep_prev=True,
    )

@router.callback_query(F.data.startswith("intens_"))
async def body_intensity_info(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    parts = callback.data.split("_")
    level = parts[-1]
    zone_key = "_".join(parts[1:-1])
    levels = {
        "soft": "Мягкая релакс-проработка",
        "med": "Классическая средняя интенсивность",
        "deep": "Глубокая спортивная проработка",
    }
    name, desc = BODY_ZONES[zone_key]
    wish_text = f"Зона: {name}; интенсивность: {levels[level]}"
    await state.update_data(booking_comment=wish_text)
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        f"💆‍♀️ <b>Зона: {name}</b>\n"
        f"<b>Выбрана интенсивность:</b> {levels[level]} (сохранено для записи ✅)\n\n"
        f"{desc}",
        kb.intensity_kb(zone_key),
        current_msg=callback.message,
        keep_prev=True,
    )

@router.callback_query(F.data == "checklist")
async def show_checklist(callback: CallbackQuery):
    await callback.answer()
    checked = user_checklists.setdefault(callback.from_user.id, set())
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        kb.checklist_text(checked),
        kb.checklist_kb(checked),
        current_msg=callback.message,
    )

@router.callback_query(F.data.startswith("chk_"))
async def toggle_checklist(callback: CallbackQuery):
    await callback.answer()
    idx = int(callback.data.split("_")[1])
    checked = user_checklists.setdefault(callback.from_user.id, set())
    if idx in checked:
        checked.remove(idx)
    else:
        checked.add(idx)
    await callback.message.edit_text(
        text=kb.checklist_text(checked),
        reply_markup=kb.checklist_kb(checked),
        parse_mode="HTML",
    )

@router.callback_query(F.data == "skin_test_start")
async def skin_test_start(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    skin_test_msg_ids[callback.message.chat.id] = []
    await state.update_data(skin_scores={"dry": 0, "oily": 0, "combo": 0, "sensitive": 0})
    await send_skin_question(callback, 0)

async def send_skin_question(callback: CallbackQuery, q_idx: int):
    q_text, options = SKIN_QUESTIONS[q_idx]
    buttons = [[InlineKeyboardButton(text=opt[0], callback_data=f"sq_{q_idx}_{opt[1]}")] for opt in options]
    buttons.append([InlineKeyboardButton(text="⬅️ Прервать тест", callback_data="skin_abort")])
    sent = await replace_screen(
        callback.bot,
        callback.message.chat.id,
        f"🧪 <b>Экспресс-тест «Тип кожи»</b>\n\n{q_text}",
        InlineKeyboardMarkup(inline_keyboard=buttons),
        current_msg=callback.message,
    )
    if sent is not None:
        skin_test_msg_ids.setdefault(callback.message.chat.id, []).append(sent.message_id)

@router.callback_query(F.data.startswith("sq_"))
async def skin_test_answer(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    _, q_idx_str, skin_type = callback.data.split("_")
    q_idx = int(q_idx_str)
    data = await state.get_data()
    scores = data.get("skin_scores", {"dry": 0, "oily": 0, "combo": 0, "sensitive": 0})
    scores[skin_type] += 1
    await state.update_data(skin_scores=scores)
    if q_idx + 1 < len(SKIN_QUESTIONS):
        await send_skin_question(callback, q_idx + 1)
    else:
        best_type = max(scores, key=scores.get)
        res_title, res_desc = SKIN_RESULTS[best_type]
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📅 Записаться на процедуру", callback_data="book_cosmetology")],
            [InlineKeyboardButton(text="⬅️ В раздел Косметология", callback_data="skin_done_cosmo")],
        ])
        sent = await replace_screen(
            callback.bot,
            callback.message.chat.id,
            f"🎉 <b>Результат теста: {res_title}</b>\n\n{res_desc}",
            markup,
            current_msg=callback.message,
        )
        if sent is not None:
            skin_test_msg_ids.setdefault(callback.message.chat.id, []).append(sent.message_id)

@router.callback_query(F.data == "skin_done_cosmo")
async def skin_done_to_cosmo(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.clear()
    chat_id = callback.message.chat.id
    for mid in skin_test_msg_ids.pop(chat_id, []):
        if mid in bot_screen_ids.get(chat_id, []):
            bot_screen_ids[chat_id].remove(mid)
        try:
            await callback.bot.delete_message(chat_id=chat_id, message_id=mid)
        except Exception:
            pass
    await replace_screen(
        callback.bot,
        chat_id,
        "✨ <b>Раздел «Косметология»</b>\nВыберите услугу, пройдите диагностику кожи или запишитесь:",
        kb.cosmetology_menu_kb(),
    )

@router.callback_query(F.data == "skin_abort")
async def skin_abort(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.clear()
    skin_test_msg_ids.pop(callback.message.chat.id, None)
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        "✨ <b>Раздел «Косметология»</b>\nВыберите услугу, пройдите диагностику кожи или запишитесь:",
        kb.cosmetology_menu_kb(),
    )

@router.callback_query(F.data == "symptom_menu")
async def symptom_menu(callback: CallbackQuery):
    await callback.answer()
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        "🩺 <b>Подбор массажа по симптомам</b>\nЧто беспокоит вас сейчас?",
        kb.symptoms_kb(),
        current_msg=callback.message,
        is_back=True,
    )

@router.callback_query(F.data.startswith("symp_"))
async def symptom_result(callback: CallbackQuery):
    await callback.answer()
    key = callback.data.replace("symp_", "")
    title, desc = SYMPTOMS[key]
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 Записаться на массаж", callback_data="book_massage")],
        [InlineKeyboardButton(text="⬅️ Назад к симптомам", callback_data="symptom_menu")],
    ])
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        f"🩺 <b>Запрос: {title}</b>\n\n{desc}",
        markup,
        current_msg=callback.message,
        keep_prev=True,
    )

@router.callback_query(F.data == "mask_timer")
async def mask_timer_menu(callback: CallbackQuery):
    await callback.answer()
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        "⏱ <b>Таймер для домашней маски</b>\nВыберите время экспозиции:",
        kb.timer_kb(),
        current_msg=callback.message,
    )

@router.callback_query(F.data.startswith("timer_"))
async def start_mask_timer(callback: CallbackQuery):
    await callback.answer()
    seconds = int(callback.data.split("_")[1])
    mins = f"{seconds // 60} мин." if seconds >= 60 else f"{seconds} сек. (демо)"
    await callback.bot.send_message(
        callback.message.chat.id,
        f"⏳ <b>Таймер запущен на {mins}</b>\nЯ пришлю уведомление, когда пора смывать маску.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ В меню", callback_data="timer_back_cosmo")]
        ]),
        parse_mode="HTML",
    )
    asyncio.create_task(timer_worker(callback.bot, callback.from_user.id, seconds))

@router.callback_query(F.data == "timer_back_cosmo")
async def timer_back_cosmo(callback: CallbackQuery):
    await callback.answer()
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        "✨ <b>Раздел «Косметология»</b>\nВыберите услугу, пройдите диагностику кожи или запишитесь:",
        kb.cosmetology_menu_kb(),
    )

async def timer_worker(bot: Bot, chat_id: int, seconds: int):
    await asyncio.sleep(seconds)
    await bot.send_message(
        chat_id,
        "🔔 <b>Время вышло!</b> Пора смывать маску тёплой водой и нанести увлажняющий крем ✨",
        parse_mode="HTML",
    )

@router.callback_query(F.data == "menu_wellness")
async def menu_wellness(callback: CallbackQuery):
    await callback.answer()
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        "🌸 <b>Календарь цикла и Wellness</b>\nВыберите фазу цикла или калькулятор самочувствия:",
        kb.wellness_kb(),
        current_msg=callback.message,
        is_back=True,
    )

@router.callback_query(F.data.startswith("phase_"))
async def cycle_phase_info(callback: CallbackQuery):
    await callback.answer()
    key = callback.data.replace("phase_", "")
    title, desc = CYCLE_PHASES[key]
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 Записаться на процедуру", callback_data="main_menu")],
        [InlineKeyboardButton(text="⬅️ Назад в Wellness", callback_data="menu_wellness")],
    ])
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        f"🌸 <b>{title}</b>\n\n{desc}",
        markup,
        current_msg=callback.message,
        keep_prev=True,
    )

@router.callback_query(F.data == "wellness_calc")
async def wellness_calc(callback: CallbackQuery):
    await callback.answer()
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        "💓 <b>Калькулятор самочувствия</b>\nКак вы оцениваете своё состояние сегодня?",
        kb.wellness_calc_kb(),
        current_msg=callback.message,
    )

@router.callback_query(F.data.startswith("wcalc_"))
async def wellness_calc_res(callback: CallbackQuery):
    await callback.answer()
    ans = {
        "wcalc_tired": "Вам показан мягкий расслабляющий массаж и питательная альгинатная маска.",
        "wcalc_stress": "Рекомендуем массаж шейно-воротниковой зоны и спа-уход с аромамаслами.",
        "wcalc_energy": "Подходящий день для глубокого моделирующего массажа или комплексного ухода за лицом.",
    }[callback.data]
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад в Wellness", callback_data="menu_wellness")]
    ])
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        f"💓 <b>Рекомендация Wellness:</b>\n\n{ans}",
        markup,
        current_msg=callback.message,
        keep_prev=True,
    )
@router.callback_query(F.data.startswith("srvbook_"))
async def book_from_map_or_card(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    chat_id = callback.message.chat.id
    booking_msg_ids[chat_id] = []
    srv_id = int(callback.data.split("_")[1])
    srv = db.get_service_by_id(srv_id)
    category = srv["category"]
    matched_specs = db.find_specialists_for_service(srv, category)
    await state.update_data(category=category, service_title=srv["title"], price=float(srv["price"]))
    if len(matched_specs) == 1:
        spec = matched_specs[0]
        await state.update_data(specialist_name=spec["full_name"])
        await state.set_state(BookingFSM.choosing_date)
        sent = await replace_screen(
            callback.bot,
            chat_id,
            f"Услуга: <b>{srv['title']}</b>\n"
            f"👩‍⚕️ Профильный специалист: <b>{spec['full_name']}</b> ({spec['position']})\n\n"
            "📆 <b>Выберите дату визита:</b>",
            kb.dates_kb(category),
            current_msg=callback.message,
        )
        track_booking_msg(chat_id, sent)
        return
    await state.set_state(BookingFSM.choosing_specialist)
    buttons = [
        [InlineKeyboardButton(text=f"{sp['full_name']} ({sp['position']})", callback_data=f"bspc_{sp['id']}")]
        for sp in matched_specs
    ]
    buttons.append([InlineKeyboardButton(text="❌ Отмена", callback_data=f"cancelbook_{category}")])
    sent = await replace_screen(
        callback.bot,
        chat_id,
        f"Услуга: <b>{srv['title']}</b>\n\n👩‍⚕️ <b>Выберите профильного специалиста:</b>",
        InlineKeyboardMarkup(inline_keyboard=buttons),
        current_msg=callback.message,
    )
    track_booking_msg(chat_id, sent)

@router.callback_query(F.data.startswith("book_"))
async def booking_start(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    chat_id = callback.message.chat.id
    booking_msg_ids[chat_id] = []
    category = callback.data.split("_")[1]
    services = db.get_services(category)
    await state.set_state(BookingFSM.choosing_service)
    await state.update_data(category=category)
    buttons = [
        [InlineKeyboardButton(text=f"{s['title']} ({s['price']} BYN)", callback_data=f"bsrv_{s['id']}")]
        for s in services
    ]
    buttons.append([InlineKeyboardButton(text="❌ Отмена", callback_data=f"cancelbook_{category}")])
    sent = await replace_screen(
        callback.bot,
        chat_id,
        "📅 <b>Выберите процедуру</b> (профильный специалист подберётся автоматически):",
        InlineKeyboardMarkup(inline_keyboard=buttons),
        current_msg=callback.message,
    )
    track_booking_msg(chat_id, sent)

@router.callback_query(BookingFSM.choosing_service, F.data.startswith("bsrv_"))
async def booking_choose_spec(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    chat_id = callback.message.chat.id
    srv_id = int(callback.data.split("_")[1])
    srv = db.get_service_by_id(srv_id)
    data = await state.get_data()
    category = data["category"]
    matched_specs = db.find_specialists_for_service(srv, category)
    await state.update_data(service_title=srv["title"], price=float(srv["price"]))
    if len(matched_specs) == 1:
        spec = matched_specs[0]
        await state.update_data(specialist_name=spec["full_name"])
        await state.set_state(BookingFSM.choosing_date)
        sent = await replace_screen(
            callback.bot,
            chat_id,
            f"Услуга: <b>{srv['title']}</b>\n"
            f"👩‍⚕️ Подобран профильный специалист: <b>{spec['full_name']}</b> ({spec['position']})\n\n"
            "📆 <b>Выберите дату визита:</b>",
            kb.dates_kb(category),
            current_msg=callback.message,
        )
        track_booking_msg(chat_id, sent)
        return
    await state.set_state(BookingFSM.choosing_specialist)
    buttons = [
        [InlineKeyboardButton(text=f"{sp['full_name']} ({sp['position']})", callback_data=f"bspc_{sp['id']}")]
        for sp in matched_specs
    ]
    buttons.append([InlineKeyboardButton(text="❌ Отмена", callback_data=f"cancelbook_{category}")])
    sent = await replace_screen(
        callback.bot,
        chat_id,
        f"Выбрана услуга: <b>{srv['title']}</b>\n\n👩‍⚕️ <b>Выберите профильного специалиста:</b>",
        InlineKeyboardMarkup(inline_keyboard=buttons),
        current_msg=callback.message,
    )
    track_booking_msg(chat_id, sent)

@router.callback_query(BookingFSM.choosing_specialist, F.data.startswith("bspc_"))
async def booking_choose_date(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    chat_id = callback.message.chat.id
    spec_id = int(callback.data.split("_")[1])
    spec = db.get_specialist_by_id(spec_id)
    data = await state.get_data()
    category = data.get("category", "cosmetology")
    await state.update_data(specialist_name=spec["full_name"])
    await state.set_state(BookingFSM.choosing_date)
    sent = await replace_screen(
        callback.bot,
        chat_id,
        f"Специалист: <b>{spec['full_name']}</b>\n\n📆 <b>Выберите дату визита:</b>",
        kb.dates_kb(category),
        current_msg=callback.message,
    )
    track_booking_msg(chat_id, sent)

@router.callback_query(BookingFSM.choosing_date, F.data.startswith("bdate_"))
async def booking_choose_time(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    chat_id = callback.message.chat.id
    date_str = callback.data.split("_")[1]
    data = await state.get_data()
    category = data.get("category", "cosmetology")
    busy = db.get_busy_slots(data["specialist_name"], date_str)
    await state.update_data(booking_date=date_str)
    await state.set_state(BookingFSM.choosing_time)
    sent = await replace_screen(
        callback.bot,
        chat_id,
        f"Дата: <b>{date_str}</b>\n\n🕒 <b>Выберите свободное время:</b>",
        kb.slots_kb(busy, category),
        current_msg=callback.message,
    )
    track_booking_msg(chat_id, sent)

@router.callback_query(BookingFSM.choosing_time, F.data == "slot_busy")
async def slot_is_busy(callback: CallbackQuery):
    await callback.answer("Это время уже занято через сайт или бота. Выберите другой слот!", show_alert=True)

@router.callback_query(BookingFSM.choosing_time, F.data.startswith("bslot_"))
async def booking_ask_phone(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    chat_id = callback.message.chat.id
    slot = callback.data.split("_")[1]
    data = await state.get_data()
    cat = data.get("category", "cosmetology")
    await state.update_data(booking_time=slot)
    await state.set_state(BookingFSM.entering_phone)
    sent = await replace_screen(
        callback.bot,
        chat_id,
        f"Время: <b>{slot}</b>\n\n"
        "📱 <b>Введите ваш номер телефона</b>\n"
        "(например, <code>+375 29 123-45-67</code>):",
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data=f"cancelbook_{cat}")]
        ]),
        current_msg=callback.message,
    )
    track_booking_msg(chat_id, sent)
    prompt_msg = await callback.bot.send_message(
        chat_id,
        "Формат: <code>+375 (XX) XXX-XX-XX</code>",
        reply_markup=ForceReply(input_field_placeholder="+375 (XX) XXX-XX-XX"),
        parse_mode="HTML",
    )
    track_booking_msg(chat_id, prompt_msg)

@router.message(BookingFSM.entering_phone)
async def booking_finish(message: Message, state: FSMContext):
    chat_id = message.chat.id
    track_booking_msg(chat_id, message)
    phone = normalize_phone(message.text or "")
    if not phone:
        err_msg = await message.answer(
            "❌ Неверный формат номера.\n"
            "Введите белорусский номер в формате <code>+375 (XX) XXX-XX-XX</code> "
            "(например, <code>+375 29 123-45-67</code> или <code>80291234567</code>):",
            reply_markup=ForceReply(input_field_placeholder="+375 (XX) XXX-XX-XX"),
            parse_mode="HTML",
        )
        track_booking_msg(chat_id, err_msg)
        return
    client_phones[message.from_user.id] = phone
    data = await state.get_data()
    wish = data.get("booking_comment", "")
    db.create_booking(
        telegram_id=message.from_user.id,
        client_name=message.from_user.full_name,
        client_phone=phone,
        category=data["category"],
        service_title=data["service_title"],
        specialist_name=data["specialist_name"],
        booking_date=data["booking_date"],
        booking_time=data["booking_time"],
        price=data["price"],
        comment=wish,
    )
    booking_msg_ids.pop(chat_id, None)
    await state.clear()
    await clear_screens(message.bot, chat_id)
    wish_line = f"\n<b>Пожелания:</b> {wish}" if wish else ""
    await message.answer(
        "✅ <b>Заявка оформлена и синхронизирована с сайтом!</b>\n\n"
        f"<b>Услуга:</b> {data['service_title']} ({data['price']} BYN)\n"
        f"<b>Мастер:</b> {data['specialist_name']}\n"
        f"<b>Дата и время:</b> {data['booking_date']} в {data['booking_time']}\n"
        f"<b>Телефон:</b> {phone}"
        f"{wish_line}\n"
        "<b>Статус:</b> ⏳ Ожидает подтверждения менеджером",
        reply_markup=kb.main_menu_kb(),
        parse_mode="HTML",
    )

@router.callback_query(F.data.startswith("cancelbook_"))
async def cancel_booking_to_catalog(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.answer("Оформление отменено")
    await clear_booking_msgs(callback.bot, callback.message.chat.id)

@router.callback_query(F.data == "my_bookings")
async def my_bookings(callback: CallbackQuery):
    await callback.answer()
    phone = client_phones.get(callback.from_user.id, "")
    bookings = db.get_user_bookings(callback.from_user.id, phone)
    if not bookings:
        await replace_screen(
            callback.bot,
            callback.message.chat.id,
            "📋 У вас пока нет активных записей.",
            InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="main_menu")]
            ]),
            current_msg=callback.message,
        )
        return
    status_map = {
        "pending": "⏳ Ожидает",
        "confirmed": "✅ Подтверждена",
        "cancelled": "❌ Отменена",
        "completed": "🏁 Завершена",
    }
    text = "📋 <b>Ваши записи (бот + сайт):</b>\n\n"
    buttons = []
    for b in bookings[:8]:
        st = status_map.get(b["status"], b["status"])
        text += f"• <b>{b['booking_date']} {b['booking_time']}</b> — {b['service_title']} ({b['specialist_name']}) [{st}]\n"
        if b["status"] in ("pending", "confirmed"):
            buttons.append([
                InlineKeyboardButton(
                    text=f"❌ Отменить запись {b['booking_date']} {b['booking_time']}",
                    callback_data=f"ucancel_{b['id']}",
                )
            ])
    buttons.append([InlineKeyboardButton(text="⬅️ В главное меню", callback_data="main_menu")])
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        text,
        InlineKeyboardMarkup(inline_keyboard=buttons),
        current_msg=callback.message,
    )

@router.callback_query(F.data.startswith("ucancel_"))
async def user_cancel_booking(callback: CallbackQuery):
    booking_id = int(callback.data.split("_")[1])
    cancelled = db.update_booking_status(booking_id, "cancelled")
    category = (cancelled or {}).get("category") or "cosmetology"
    title = "Косметология" if category == "cosmetology" else "Массаж"
    await callback.answer("Запись отменена, слот освобождён!")
    await render_catalog_screen(
        callback.bot,
        callback.message.chat.id,
        category,
        header=f"📖 <b>Каталог процедур — {title}</b>\nЗапись отменена. Вы можете выбрать другую процедуру:",
        current_msg=callback.message,
    )

@router.callback_query(F.data == "contact_manager")
async def contact_manager(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    saved_phone = client_phones.get(callback.from_user.id)
    if not saved_phone:
        await state.set_state(ManagerFSM.entering_contact_phone)
        await replace_screen(
            callback.bot,
            callback.message.chat.id,
            "📱 <b>Связь с менеджером</b>\n\n"
            "Оставьте ваш номер телефона в формате <code>+375 (XX) XXX-XX-XX</code>\n"
            "(например, <code>+375 29 123-45-67</code>):",
            InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="❌ Отмена", callback_data="main_menu")]
            ]),
            current_msg=callback.message,
        )
        await callback.bot.send_message(
            callback.message.chat.id,
            "Формат: <code>+375 (XX) XXX-XX-XX</code>",
            reply_markup=ForceReply(input_field_placeholder="+375 (XX) XXX-XX-XX"),
            parse_mode="HTML",
        )
    else:
        await state.set_state(ManagerFSM.sending_question)
        await replace_screen(
            callback.bot,
            callback.message.chat.id,
            f"💬 <b>Переписка с менеджером</b>\nВаш телефон: <code>{saved_phone}</code>\n\n"
            "Напишите ваш вопрос в чат:",
            InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✏️ Изменить телефон", callback_data="change_contact_phone")],
                [InlineKeyboardButton(text="❌ Отмена", callback_data="main_menu")],
            ]),
            current_msg=callback.message,
        )

@router.callback_query(F.data == "change_contact_phone")
async def change_contact_phone(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.set_state(ManagerFSM.entering_contact_phone)
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        "📱 Введите новый номер телефона в формате <code>+375 (XX) XXX-XX-XX</code> "
        "(например, <code>+375 29 123-45-67</code>):",
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="main_menu")]
        ]),
        current_msg=callback.message,
    )
    await callback.bot.send_message(
        callback.message.chat.id,
        "Формат: <code>+375 (XX) XXX-XX-XX</code>",
        reply_markup=ForceReply(input_field_placeholder="+375 (XX) XXX-XX-XX"),
        parse_mode="HTML",
    )

@router.message(ManagerFSM.entering_contact_phone)
async def save_contact_phone(message: Message, state: FSMContext):
    phone = normalize_phone(message.text or "")
    if not phone:
        await message.answer(
            "❌ Неверный формат номера.\n"
            "Введите номер в формате <code>+375 (XX) XXX-XX-XX</code> "
            "(например, <code>+375 29 123-45-67</code>):",
            reply_markup=ForceReply(input_field_placeholder="+375 (XX) XXX-XX-XX"),
            parse_mode="HTML",
        )
        return
    client_phones[message.from_user.id] = phone
    await state.set_state(ManagerFSM.sending_question)
    await replace_screen(
        message.bot,
        message.chat.id,
        f"✅ Телефон <code>{phone}</code> сохранён.\n\n💬 Теперь напишите ваш вопрос менеджеру:",
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="main_menu")]
        ]),
    )

@router.message(ManagerFSM.sending_question)
async def forward_question(message: Message, state: FSMContext):
    await state.clear()
    question_text = (message.text or "").strip()
    if not question_text:
        await message.answer("Пожалуйста, отправьте вопрос текстом.", reply_markup=kb.main_menu_kb())
        return
    uid = message.from_user.id
    phone = client_phones.get(uid, "не указан")
    client_questions[uid] = question_text
    item = {
        "id": len(support_threads) + 1,
        "client_id": uid,
        "client_name": message.from_user.full_name,
        "phone": phone,
        "text": question_text,
        "answered": False,
    }
    support_threads.append(item)
    reply_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"↩️ Ответить (#{item['id']})", callback_data=f"treply_{item['id']}")]
    ])
    for mgr_id in manager_chat_ids:
        try:
            await message.bot.send_message(
                mgr_id,
                f"📩 <b>Новое сообщение от клиентки (#{item['id']})</b>\n"
                f"<b>Клиентка:</b> {item['client_name']}\n"
                f"<b>Телефон:</b> {item['phone']}\n"
                f"<b>Вопрос:</b> {item['text']}",
                reply_markup=reply_kb,
                parse_mode="HTML",
            )
        except Exception:
            pass
    await clear_screens(message.bot, message.chat.id)
    await message.answer(
        "✅ Сообщение отправлено менеджеру! Он ответит прямо здесь в чате или перезвонит по указанному номеру.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💬 Написать ещё", callback_data="contact_manager")],
            [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="main_menu")],
        ]),
        parse_mode="HTML",
    )

@router.callback_query(F.data == "manager_login")
async def manager_login(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.set_state(ManagerFSM.entering_password)
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        "🔐 <b>Вход в панель менеджера</b>\nВведите пароль доступа:",
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="main_menu")]
        ]),
        current_msg=callback.message,
    )

@router.message(ManagerFSM.entering_password)
async def check_manager_password(message: Message, state: FSMContext):
    if (message.text or "").strip() == MANAGER_PASSWORD:
        manager_chat_ids.add(message.from_user.id)
        await state.clear()
        await show_manager_panel(message)
    else:
        await message.answer("❌ Неверный пароль. Попробуйте ещё раз или нажмите /start для выхода.")

async def show_manager_panel(target: Message | CallbackQuery):
    pending = db.get_pending_bookings()
    open_msgs = [t for t in support_threads if not t["answered"]]
    text = (
        f"🛠 <b>Панель менеджера</b>\n"
        f"Новых заявок: {len(pending)} | Новых сообщений: {len(open_msgs)}\n\n"
    )
    buttons = []
    if not pending:
        text += "Новых заявок, ожидающих подтверждения, сейчас нет."
    else:
        for b in pending[:6]:
            tg_id = b.get("telegram_id")
            q_text = client_questions.get(tg_id) or b.get("comment") or "—"
            text += (
                f"🔹 <b>Заявка #{b['id']}</b>: {b['service_title']}\n"
                f"Клиент: {b['client_name']} ({b['client_phone']})\n"
                f"Мастер: {b['specialist_name']} | {b['booking_date']} в {b['booking_time']}\n"
                f"Сообщение / пожелания: {q_text}\n\n"
            )
            buttons.append([
                InlineKeyboardButton(text=f"✅ Ответить и принять #{b['id']}", callback_data=f"mconf_{b['id']}"),
                InlineKeyboardButton(text=f"❌ Отклонить #{b['id']}", callback_data=f"mrej_{b['id']}"),
            ])
    buttons.append([InlineKeyboardButton(text=f"💬 Переписка с клиентками ({len(open_msgs)})", callback_data="mgr_threads")])
    buttons.append([InlineKeyboardButton(text="🔄 Обновить список", callback_data="mgr_refresh")])
    buttons.append([InlineKeyboardButton(text="🚪 Выйти в главное меню", callback_data="main_menu")])
    markup = InlineKeyboardMarkup(inline_keyboard=buttons)
    if isinstance(target, Message):
        await replace_screen(target.bot, target.chat.id, text, markup)
    else:
        await target.answer()
        await replace_screen(target.bot, target.message.chat.id, text, markup, current_msg=target.message)

@router.callback_query(F.data == "mgr_threads")
async def mgr_show_threads(callback: CallbackQuery):
    await callback.answer()
    if not support_threads:
        await replace_screen(
            callback.bot,
            callback.message.chat.id,
            "💬 Сообщений от клиенток пока нет.",
            InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ Назад в панель менеджера", callback_data="mgr_refresh")]
            ]),
            current_msg=callback.message,
            is_back=True,
        )
        return
    text = "💬 <b>Сообщения от клиенток (можно ответить или позвонить):</b>\n\n"
    buttons = []
    for t in support_threads[-6:]:
        mark = "✅" if t["answered"] else "🆕"
        text += (
            f"{mark} <b>#{t['id']} — {t['client_name']}</b>\n"
            f"Телефон: {t['phone']}\n"
            f"Вопрос: {t['text']}\n\n"
        )
        buttons.append([
            InlineKeyboardButton(text=f"↩️ Ответить #{t['id']}", callback_data=f"treply_{t['id']}")
        ])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад в панель менеджера", callback_data="mgr_refresh")])
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        text,
        InlineKeyboardMarkup(inline_keyboard=buttons),
        current_msg=callback.message,
        is_back=True,
    )

@router.callback_query(F.data.startswith("treply_"))
async def mgr_reply_thread_prompt(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    thread_id = int(callback.data.split("_")[1])
    await state.set_state(ManagerFSM.replying_to_thread)
    await state.update_data(reply_thread_id=thread_id)
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        f"✍️ Введите ответ клиентке на сообщение <b>#{thread_id}</b>:",
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="mgr_refresh")]
        ]),
        current_msg=callback.message,
    )

@router.message(ManagerFSM.replying_to_thread)
async def mgr_reply_thread_send(message: Message, state: FSMContext):
    reply_text = (message.text or "").strip()
    if not reply_text:
        await message.answer("Введите текст ответа.")
        return
    data = await state.get_data()
    thread_id = data["reply_thread_id"]
    await state.clear()
    item = next((t for t in support_threads if t["id"] == thread_id), None)
    if item:
        item["answered"] = True
        try:
            await message.bot.send_message(
                item["client_id"],
                f"💬 <b>Ответ менеджера студии:</b>\n\n{reply_text}",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="💬 Ответить менеджеру", callback_data="contact_manager")],
                    [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="main_menu")],
                ]),
                parse_mode="HTML",
            )
        except Exception:
            pass
    await message.answer(f"✅ Ответ на сообщение #{thread_id} отправлен клиентке.")
    await show_manager_panel(message)

@router.callback_query(F.data == "mgr_refresh")
async def mgr_refresh(callback: CallbackQuery):
    await show_manager_panel(callback)

@router.callback_query(F.data.startswith("mconf_"))
async def manager_confirm_prompt(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    booking_id = int(callback.data.split("_")[1])
    await state.set_state(ManagerFSM.confirming_with_reply)
    await state.update_data(confirm_booking_id=booking_id)
    await replace_screen(
        callback.bot,
        callback.message.chat.id,
        f"✍️ Введите ответ клиентке для заявки <b>#{booking_id}</b> — после отправки заявка будет принята:",
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="mgr_refresh")]
        ]),
        current_msg=callback.message,
    )

@router.message(ManagerFSM.confirming_with_reply)
async def manager_confirm_finish(message: Message, state: FSMContext):
    reply_text = (message.text or "").strip()
    if not reply_text:
        await message.answer("Введите текст ответа для клиентки.")
        return
    data = await state.get_data()
    booking_id = data["confirm_booking_id"]
    await state.clear()
    booking = db.update_booking_status(booking_id, "confirmed")
    if booking and booking.get("telegram_id"):
        tg_id = booking["telegram_id"]
        client_questions.pop(tg_id, None)
        try:
            await message.bot.send_message(
                tg_id,
                "🔔 <b>Ваша запись подтверждена!</b>\n\n"
                f"Услуга: <b>{booking['service_title']}</b> ({booking['booking_date']} в {booking['booking_time']})\n"
                f"<b>Ответ менеджера:</b> {reply_text}",
                parse_mode="HTML",
            )
        except Exception:
            pass
    await message.answer(f"✅ Заявка #{booking_id} принята, ответ отправлен клиентке.")
    await show_manager_panel(message)

@router.callback_query(F.data.startswith("mrej_"))
async def manager_reject(callback: CallbackQuery):
    booking_id = int(callback.data.split("_")[1])
    booking = db.update_booking_status(booking_id, "cancelled")
    if booking and booking.get("telegram_id"):
        client_questions.pop(booking["telegram_id"], None)
        try:
            await callback.bot.send_message(
                booking["telegram_id"],
                "🔔 <b>Обновление статуса вашей записи!</b>\n\n"
                f"Запись на <b>{booking['service_title']}</b> ({booking['booking_date']} в {booking['booking_time']}) "
                "<b>❌ отклонена</b> менеджером студии.",
                parse_mode="HTML",
            )
        except Exception:
            pass
    await callback.answer("Заявка отклонена!")
    await show_manager_panel(callback)

async def _health_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    await reader.read(1024)
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\nOK")
    await writer.drain()
    writer.close()
    await writer.wait_closed()

async def main():
    port = int(os.getenv("PORT", "8080"))
    server = await asyncio.start_server(_health_handler, "0.0.0.0", port)
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    try:
        await dp.start_polling(bot)
    finally:
        server.close()
        await server.wait_closed()

if __name__ == "__main__":
    asyncio.run(main())
