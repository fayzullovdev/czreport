
# =========================== bot.py ===========================
# -*- coding: utf-8 -*-
from __future__ import annotations
"""COOLZM Report Bot — профессиональный Telegram‑бот для приёма жалоб.

Функциональность
----------------
• Пошаговый мастер: Сервер → Ник → SteamID/профиль (можно пропустить) → Категория → Шаблон/собственное описание → Доказательства (медиа/ссылки) → Превью → Отправка.
• Доказательства: фото/видео/файлы/ссылки, с кнопкой «Готово».
• Из превью доступны кнопки редактирования каждого поля.
• Отправка в один или несколько админ‑чатов.
• Кнопки в админ‑чате: «Взять», «Отклонить», «Завершить», «Ответить автору» (пересылка ответа может быть включена дополнительно).
• Антиспам + (опционально) окно приёма по времени.

Установка
---------
  pip install python-telegram-bot==21.5

Запуск
------
  python bot.py

Тесты (smoke‑tests без Telegram)
--------------------------------
  python bot.py --selftest
"""

import argparse
import logging
import re
from dataclasses import dataclass, field
from importlib import import_module
from typing import Any, Dict, Iterable, List

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

# ===== Логирование =====
logging.basicConfig(
    format="%(asctime)s | %(levelname)5s | %(name)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("cs16-report-bot")

# ===== Конфигурация =====
cfg = import_module("config")
BOT_TOKEN: str = getattr(cfg, "BOT_TOKEN")
ADMIN_CHAT_ID = getattr(cfg, "ADMIN_CHAT_ID")
PROJECT_NAME: str = getattr(cfg, "PROJECT_NAME", "CS 1.6")
SERVERS = list(getattr(cfg, "SERVERS", []))
CATEGORIES = list(getattr(cfg, "CATEGORIES", []))
REASON_TEMPLATES = list(getattr(cfg, "REASON_TEMPLATES", []))
ENABLE_TIME_WINDOW: bool = bool(getattr(cfg, "ENABLE_TIME_WINDOW", False))
WINDOW_TZ: str = getattr(cfg, "WINDOW_TZ", "Asia/Tashkent")
WINDOW_START_H: int = int(getattr(cfg, "WINDOW_START_H", 7))
WINDOW_END_H: int = int(getattr(cfg, "WINDOW_END_H", 15))
RATE_LIMIT_SECONDS: int = int(getattr(cfg, "RATE_LIMIT_SECONDS", 45))

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN не задан в config.py")
if ADMIN_CHAT_ID in (None, ""):
    raise RuntimeError("ADMIN_CHAT_ID не задан в config.py")

# Приводим ADMIN_CHAT_ID к списку
if isinstance(ADMIN_CHAT_ID, (int, str)):
    ADMIN_CHATS: List[int | str] = [ADMIN_CHAT_ID]
elif isinstance(ADMIN_CHAT_ID, Iterable):
    ADMIN_CHATS = list(ADMIN_CHAT_ID)
else:
    raise RuntimeError("ADMIN_CHAT_ID должен быть числом/строкой или списком")

# ===== Состояния диалога =====
(ASK_SERVER, ASK_OFFENDER, ASK_STEAM, ASK_CATEGORY, ASK_REASON, ASK_EVIDENCE, ASK_PREVIEW) = range(7)

# ===== Модель данных =====
@dataclass
class Evidence:
    links: List[str] = field(default_factory=list)
    photos: List[str] = field(default_factory=list)   # file_id
    videos: List[str] = field(default_factory=list)   # file_id
    docs: List[str]   = field(default_factory=list)   # file_id

@dataclass
class Report:
    reporter_id: int
    reporter_name: str
    server_key: str = ""
    server_label: str = ""
    offender: str = ""
    steam: str = ""
    category_key: str = ""
    category_label: str = ""
    reason: str = ""
    evidence: Evidence = field(default_factory=Evidence)

    @staticmethod
    def esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    @staticmethod
    def linkify(s: str) -> str:
        x = Report.esc(s)
        return f"<a href=\"{x}\">{x}</a>"

    def html_preview(self) -> str:
        return "\n".join([
            f"🛡️ <b>{Report.esc(PROJECT_NAME)}</b> • <b>Предпросмотр жалобы</b>",
            f"🗺️ <b>Сервер:</b> {Report.esc(self.server_label) or '—'}",
            f"🎮 <b>Нарушитель:</b> {Report.esc(self.offender) or '—'}",
            f"🆔 <b>SteamID/профиль:</b> {Report.linkify(self.steam) if self.steam else '—'}",
            f"📂 <b>Категория:</b> {Report.esc(self.category_label) or '—'}",
            f"📝 <b>Описание:</b> {Report.esc(self.reason) or '—'}",
            (
                "📎 <b>Доказательства:</b> "
                f"🔗 ссылки — {len(self.evidence.links)}; "
                f"🖼️ фото — {len(self.evidence.photos)}; "
                f"🎞️ видео — {len(self.evidence.videos)}; "
                f"📄 файлы — {len(self.evidence.docs)}"
            ),
            "",
            "Проверьте корректность данных. Нажмите <b>«Отправить»</b> либо измените нужные поля."
        ])


    def html_final(self) -> str:
        return "\n".join([
            f"🛡️ <b>{Report.esc(PROJECT_NAME)}</b> • <b>Новая жалоба</b>",
            f"👤 <b>Заявитель:</b> {Report.esc(self.reporter_name)} (ID: <code>{self.reporter_id}</code>)",
            f"🗺️ <b>Сервер:</b> {Report.esc(self.server_label)}",
            f"🎮 <b>Нарушитель:</b> {Report.esc(self.offender)}",
            f"🆔 <b>SteamID/профиль:</b> {Report.linkify(self.steam) if self.steam else '—'}",
            f"📂 <b>Категория:</b> {Report.esc(self.category_label)}",
            f"📝 <b>Описание:</b> {Report.esc(self.reason)}",
            (
                "📎 <b>Доказательства:</b> "
                f"🔗 ссылки — {len(self.evidence.links)}; "
                f"🖼️ фото — {len(self.evidence.photos)}; "
                f"🎞️ видео — {len(self.evidence.videos)}; "
                f"📄 файлы — {len(self.evidence.docs)}"
            ),
        ])


# ===== Клавиатуры =====

def kb_servers(page: int = 0, per_page: int = 6) -> InlineKeyboardMarkup:
    start = page * per_page
    chunk = SERVERS[start:start + per_page]
    rows = [[InlineKeyboardButton(text=label, callback_data=f"srv:{key}")] for (label, key) in chunk]
    nav = []
    if start > 0:
        nav.append(InlineKeyboardButton("⬅️", callback_data=f"srvpage:{page-1}"))
    if start + per_page < len(SERVERS):
        nav.append(InlineKeyboardButton("➡️", callback_data=f"srvpage:{page+1}"))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(rows)

def kb_categories() -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=label, callback_data=f"cat:{key}")] for (label, key) in CATEGORIES]
    rows.append([InlineKeyboardButton("↩️ Назад", callback_data="back:server")])
    return InlineKeyboardMarkup(rows)

def kb_reason_templates() -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=(t if len(t) <= 40 else t[:40] + "…"), callback_data=f"tpl:{i}")] for i, t in enumerate(REASON_TEMPLATES)]
    rows.append([InlineKeyboardButton("✍️ Ввести свою формулировку", callback_data="tpl:custom")])
    rows.append([InlineKeyboardButton("↩️ Назад", callback_data="back:category")])
    return InlineKeyboardMarkup(rows)

def kb_evidence() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Добавить фото / видео / файл", callback_data="ev:how")],
        [InlineKeyboardButton("🔗 Добавить ссылки", callback_data="ev:links")],
        [InlineKeyboardButton("✅ Готово", callback_data="ev:done"), InlineKeyboardButton("↩️ Назад", callback_data="back:reason")],
    ])

def kb_preview() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🚀 Отправить", callback_data="pv:send"), InlineKeyboardButton("❌ Отменить", callback_data="pv:cancel")],
        [InlineKeyboardButton("✏️ Сервер", callback_data="edit:server"), InlineKeyboardButton("✏️ Игрок", callback_data="edit:offender")],
        [InlineKeyboardButton("✏️ SteamID", callback_data="edit:steam"), InlineKeyboardButton("✏️ Категория", callback_data="edit:category")],
        [InlineKeyboardButton("✏️ Описание", callback_data="edit:reason"), InlineKeyboardButton("✏️ Доказательства", callback_data="edit:evidence")],
    ])

def kb_admin(report_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Взять в работу", callback_data=f"ad:claim:{report_id}"), InlineKeyboardButton("🚫 Отклонить", callback_data=f"ad:reject:{report_id}")],
        [InlineKeyboardButton("✔️ Завершить", callback_data=f"ad:close:{report_id}"), InlineKeyboardButton("✉️ Ответить автору", callback_data=f"ad:reply:{report_id}")],
    ])

# ===== Служебные утилиты =====
LAST_REPORT_TS: Dict[int, float] = {}

def within_time_window() -> bool:
    if not ENABLE_TIME_WINDOW:
        return True
    try:
        from datetime import datetime
        import zoneinfo
        tz = zoneinfo.ZoneInfo(WINDOW_TZ)
        now = datetime.now(tz)
        return WINDOW_START_H <= now.hour < WINDOW_END_H
    except Exception:
        # Если что-то пошло не так с таймзоной — не блокируем приём
        return True

# ===== Хэндлеры диалога =====
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from time import time
    uid = update.effective_user.id
    if not within_time_window():
        await update.effective_message.reply_text(
            f"Приём жалоб закрыт. График: {WINDOW_START_H:02d}:00–{WINDOW_END_H:02d}:00 ({WINDOW_TZ}).")
        return ConversationHandler.END
    if (ts := LAST_REPORT_TS.get(uid)) and time() - ts < RATE_LIMIT_SECONDS:
        left = int(RATE_LIMIT_SECONDS - (time() - ts))
        await update.effective_message.reply_text(
            f"Слишком часто. Подождите {left} сек. перед созданием новой жалобы.")
        return ConversationHandler.END

    context.user_data["report"] = Report(reporter_id=uid, reporter_name=update.effective_user.full_name)
    await update.effective_message.reply_text("Выберите сервер CS 1.6:", reply_markup=kb_servers(0))
    return ASK_SERVER

async def pick_server_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    data = q.data or ""
    if data.startswith("srvpage:"):
        page = int(data.split(":", 1)[1])
        await q.edit_message_reply_markup(reply_markup=kb_servers(page))
        return ASK_SERVER
    if data.startswith("srv:"):
        key = data.split(":", 1)[1]
        d = dict(SERVERS)
        rep: Report = context.user_data["report"]
        rep.server_key, rep.server_label = key, d.get(key, key)
        await q.edit_message_text(
            f"Сервер: {rep.server_label}\n\nУкажите ник нарушителя (например: Player123).")
        return ASK_OFFENDER

async def ask_offender(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rep: Report = context.user_data["report"]
    rep.offender = update.effective_message.text.strip()
    await update.effective_message.reply_text(
        "Укажите SteamID/ссылку на профиль (или нажмите «Пропустить»)",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ Пропустить", callback_data="steam:skip")]])
    )
    return ASK_STEAM

async def steam_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    if q.data == "steam:skip":
        await q.edit_message_text("Выберите категорию нарушения:", reply_markup=kb_categories())
        return ASK_CATEGORY

async def ask_steam(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rep: Report = context.user_data["report"]
    rep.steam = update.effective_message.text.strip()
    await update.effective_message.reply_text("Выберите категорию нарушения:", reply_markup=kb_categories())
    return ASK_CATEGORY

async def pick_category_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    data = q.data or ""
    rep: Report = context.user_data["report"]
    if data == "back:server":
        await q.edit_message_text("Выберите сервер CS 1.6:")
        await q.edit_message_reply_markup(reply_markup=kb_servers(0))
        return ASK_SERVER
    if data.startswith("cat:"):
        key = data.split(":", 1)[1]
        d = dict(CATEGORIES)
        rep.category_key, rep.category_label = key, d.get(key, key)
        await q.edit_message_text("Выберите шаблон причины или введите собственное описание:", reply_markup=kb_reason_templates())
        return ASK_REASON

async def pick_template_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    data = q.data or ""
    rep: Report = context.user_data["report"]
    if data == "back:category":
        await q.edit_message_text("Выберите категорию нарушения:")
        await q.edit_message_reply_markup(reply_markup=kb_categories())
        return ASK_CATEGORY
    if data == "tpl:custom":
        await q.edit_message_text("Опишите ситуацию: карта, время, действия нарушителя.")
        return ASK_REASON
    if data.startswith("tpl:"):
        idx = int(data.split(":", 1)[1])
        t = REASON_TEMPLATES[idx] if 0 <= idx < len(REASON_TEMPLATES) else ""
        rep.reason = t.replace("{map}", "<укажите карту>").replace("{offender}", rep.offender)
        await q.edit_message_text(
            "Пришлите доказательства: фото/видео/файлы/ссылки. Когда закончите — нажмите «Готово».")
        await q.edit_message_reply_markup(reply_markup=kb_evidence())
        return ASK_EVIDENCE

async def ask_reason(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rep: Report = context.user_data["report"]
    rep.reason = update.effective_message.text.strip()
    await update.effective_message.reply_text(
        "Пришлите доказательства: фото/видео/файлы/ссылки. Когда закончите — нажмите «Готово».",
        reply_markup=kb_evidence()
    )
    return ASK_EVIDENCE

# ===== Добавление доказательств =====
LINK_RE = re.compile(r"https?://\S+", re.I)

async def evidence_buttons_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    data = q.data or ""
    if data == "ev:how":
        await q.edit_message_text(
            "Отправьте медиа или файл одним сообщением — я прикреплю его к жалобе.", reply_markup=kb_evidence())
        return ASK_EVIDENCE
    if data == "ev:links":
        await q.edit_message_text(
            "Пришлите одну или несколько ссылок (через пробел или с новой строки).", reply_markup=kb_evidence())
        return ASK_EVIDENCE
    if data == "ev:done":
        rep: Report = context.user_data["report"]
        await q.edit_message_text(rep.html_preview(), parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        await q.edit_message_reply_markup(reply_markup=kb_preview())
        return ASK_PREVIEW

async def evidence_link_or_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rep: Report = context.user_data["report"]
    ev = rep.evidence
    msg = update.effective_message
    if msg.text:
        links = LINK_RE.findall(msg.text)
        if links:
            ev.links.extend(links)
            await msg.reply_text(
                f"Добавлено ссылок: {len(links)}. Продолжайте добавлять или нажмите «Готово».")
            return ASK_EVIDENCE
    if msg.photo:
        ev.photos.append(msg.photo[-1].file_id)
        await msg.reply_text("Фото добавлено. Можно ещё или «Готово».")
        return ASK_EVIDENCE
    if msg.video:
        ev.videos.append(msg.video.file_id)
        await msg.reply_text("Видео добавлено. Можно ещё или «Готово».")
        return ASK_EVIDENCE
    if msg.document:
        ev.docs.append(msg.document.file_id)
        await msg.reply_text("Файл добавлен. Можно ещё или «Готово».")
        return ASK_EVIDENCE
    await msg.reply_text("Сообщение не распознано как доказательство. Пришлите медиа/файл или ссылку.")
    return ASK_EVIDENCE

# ===== Превью и отправка =====
async def preview_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    data = q.data or ""
    rep: Report = context.user_data["report"]

    if data == "pv:cancel":
        context.user_data.pop("report", None)
        await q.edit_message_text("Жалоба отменена. Чтобы начать заново, отправьте /start.")
        return ConversationHandler.END

    if data == "pv:send":
        # Финальное сообщение с кнопками для админов
        final = rep.html_final()
        for chat in ADMIN_CHATS:
            m = await context.bot.send_message(
                chat_id=chat,
                text=final,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=kb_admin(report_id=rep.reporter_id),
            )
            # Медиа прицепим ответом в треде
            media_group = []
            for pid in rep.evidence.photos[:10]:
                media_group.append(InputMediaPhoto(media=pid))
            for vid in rep.evidence.videos[:10 - len(media_group)]:
                media_group.append(InputMediaVideo(media=vid))
            for doc in rep.evidence.docs[:10 - len(media_group)]:
                media_group.append(InputMediaDocument(media=doc))
            if media_group:
                try:
                    await context.bot.send_media_group(chat_id=chat, media=media_group, reply_to_message_id=m.message_id)
                except Exception as e:
                    log.warning("send_media_group failed: %s", e)
            if rep.evidence.links:
                try:
                    await context.bot.send_message(chat_id=chat, text="Ссылки:\n" + "\n".join(rep.evidence.links), reply_to_message_id=m.message_id)
                except Exception:
                    pass
        from time import time
        LAST_REPORT_TS[rep.reporter_id] = time()
        context.user_data.pop("report", None)
        await q.edit_message_text("Готово! Жалоба отправлена администраторам. Благодарим за помощь.")
        return ConversationHandler.END

    # Редактирование из превью
    mapping = {
        "edit:server": (ASK_SERVER, "Выберите сервер CS 1.6:", kb_servers(0)),
        "edit:offender": (ASK_OFFENDER, "Укажите ник нарушителя:", None),
        "edit:steam": (ASK_STEAM, "Укажите SteamID/ссылку на профиль (или нажмите «Пропустить»):",
                         InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ Пропустить", callback_data="steam:skip")]])),
        "edit:category": (ASK_CATEGORY, "Выберите категорию нарушения:", kb_categories()),
        "edit:reason": (ASK_REASON, "Опишите ситуацию или выберите шаблон:", kb_reason_templates()),
        "edit:evidence": (ASK_EVIDENCE, "Пришлите доказательства (медиа/ссылки) и нажмите «Готово»:", kb_evidence()),
    }
    if data in mapping:
        state, text, kb = mapping[data]
        await q.edit_message_text(text)
        if kb:
            await q.edit_message_reply_markup(reply_markup=kb)
        return state

# ===== Кнопки для админов в админ‑чатах =====
async def admin_panel_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    data = q.data or ""
    if not data.startswith("ad:"):
        return
    _, action, rid_s = data.split(":", 2)
    tag = {"claim": "В РАБОТЕ", "reject": "ОТКЛОНЕНО", "close": "ЗАВЕРШЕНО"}.get(action, "")
    if action == "reply":
        await q.message.reply_text(
            "Ответьте на это сообщение текстом — я перешлю автору (функция пересылки будет добавлена по запросу)."
        )
        return
    if tag:
        try:
            await q.message.edit_text(q.message.html_text + f"\n\n<b>Статус:</b> {tag}", parse_mode=ParseMode.HTML, reply_markup=q.message.reply_markup)
        except Exception:
            pass

# ===== Отмена =====
async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("report", None)
    await update.effective_message.reply_text("Диалог отменён. Чтобы начать заново, используйте /start.")
    return ConversationHandler.END

# ===== Самотесты (без Telegram) =====
def _selftests() -> int:
    """Лёгкие проверки без телеги: клавиатуры, парсер ссылок, HTML."""
    # 1) Клавиатура серверов: не пустая и содержит callback_data вида srv:
    kb = kb_servers(0)
    assert any(btn.callback_data.startswith("srv:") for row in kb.inline_keyboard for btn in row), "kb_servers пустая"
    # 2) Парсер ссылок
    links = LINK_RE.findall("см. https://youtu.be/xxx и http://imgur.com/a/b")
    assert len(links) == 2 and links[0].startswith("https://"), "Парсер ссылок не сработал"
    # 3) HTML превью/финал не падают
    rep = Report(123, "Tester"); rep.server_label = "Public #1"; rep.offender = "Player"; rep.category_label = "Читы"; rep.reason = "Подозрение на WH"
    _ = rep.html_preview(); _ = rep.html_final()
    print("Selftests passed ✔")
    return 0

# ===== Точка входа =====
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CS 1.6 Report Bot")
    parser.add_argument("--selftest", action="store_true", help="Запустить встроенные проверки и выйти")
    args = parser.parse_args(argv)

    if args.selftest:
        return _selftests()

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    conv = ConversationHandler(
        entry_points=[CommandHandler("start", cmd_start), CommandHandler("report", cmd_start)],
        states={
            ASK_SERVER: [CallbackQueryHandler(pick_server_cb, pattern=r"^srv(?!.*:page)|^srvpage:")],
            ASK_OFFENDER: [MessageHandler(filters.TEXT & ~filters.COMMAND, ask_offender)],
            ASK_STEAM: [CallbackQueryHandler(steam_cb, pattern=r"^steam:skip$"), MessageHandler(filters.TEXT & ~filters.COMMAND, ask_steam)],
            ASK_CATEGORY: [CallbackQueryHandler(pick_category_cb)],
            ASK_REASON: [CallbackQueryHandler(pick_template_cb), MessageHandler(filters.TEXT & ~filters.COMMAND, ask_reason)],
            ASK_EVIDENCE: [CallbackQueryHandler(evidence_buttons_cb), MessageHandler(~filters.COMMAND, evidence_link_or_media)],
            ASK_PREVIEW: [CallbackQueryHandler(preview_cb)],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        name="cs16_report_conv",
        persistent=False,
    )

    app.add_handler(conv)
    app.add_handler(CallbackQueryHandler(admin_panel_cb, pattern=r"^ad:"))

    log.info("Бот запущен. Ожидаю сообщения…")
    app.run_polling(allowed_updates=["message", "callback_query"])  # удерживает процесс
    return 0


if __name__ == "__main__":
    raise SystemExit(main())