import os
import re
import sys
import time
import logging
import threading
from typing import Optional, List, Dict, Any, Union, Tuple
import requests

from src.config import AppConfig
from src.pipeline import LeadAcquisitionPipeline, RunMetrics

logger = logging.getLogger(__name__)

class TelegramLeadBot:
    """
    Telegram Bot Controller for the Real Estate Lead Engine.
    Allows triggering lead scraping, email outreach, follow-ups, and
    retrieving PDF reports directly from a mobile Telegram chat.
    """
    def __init__(
        self,
        bot_token: Optional[str] = None,
        authorized_chat_id: Optional[Union[str, int]] = None,
        pipeline: Optional[LeadAcquisitionPipeline] = None,
        pdf_report_path: str = "reports/daily_lead_report.pdf",
        social_dm_csv_path: str = "social_dm_leads.csv",
        social_dm_pdf_path: str = "reports/social_dm_leads.pdf",
        offset_file: str = ".telegram_offset"
    ):
        self.bot_token = bot_token or os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        
        # Load authorized chat ID(s)
        raw_chat_id = authorized_chat_id or os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        self.authorized_chat_ids = set()
        if raw_chat_id:
            for cid in str(raw_chat_id).split(","):
                clean = cid.strip()
                if clean:
                    self.authorized_chat_ids.add(clean)

        self._pipeline = pipeline
        self.pdf_report_path = pdf_report_path
        self.social_dm_csv_path = social_dm_csv_path
        self.social_dm_pdf_path = social_dm_pdf_path
        self.offset_file = offset_file
        self.session = requests.Session()
        self.base_url = f"https://api.telegram.org/bot{self.bot_token}"
        self._run_lock = threading.Lock()
        self._active_threads: List[threading.Thread] = []

    @property
    def pipeline(self) -> LeadAcquisitionPipeline:
        if self._pipeline is None:
            config = AppConfig()
            self._pipeline = LeadAcquisitionPipeline(
                csv_path=config.locations_csv_path,
                db_path=config.database_path,
                pdf_path=config.pdf_report_path,
                dry_run=config.dry_run,
                max_daily_emails=config.max_daily_emails,
                min_delay=config.email_min_delay_sec,
                max_delay=config.email_max_delay_sec,
                sender_email=config.sender_email,
                sender_password=config.sender_password,
                sender_name=config.sender_name,
                portfolio_url=config.portfolio_url,
                maps_api_key=config.google_maps_api_key,
                gemini_api_key=config.gemini_api_key
            )
        return self._pipeline

    def is_authorized(self, chat_id: Union[str, int]) -> bool:
        """
        Ensures only the authorized owner can trigger engine operations.
        """
        if not self.authorized_chat_ids:
            return False
        return str(chat_id) in self.authorized_chat_ids

    def send_message(self, chat_id: Union[str, int], text: str, parse_mode: str = "Markdown") -> bool:
        """
        Sends a text message to the specified Telegram chat.
        Falls back to plain text if Markdown parsing fails.
        """
        if not self.bot_token:
            logger.warning("TELEGRAM_BOT_TOKEN not configured. Skipping send_message.")
            return False

        url = f"{self.base_url}/sendMessage"
        payload = {
            "chat_id": str(chat_id),
            "text": text,
            "parse_mode": parse_mode
        }
        try:
            resp = self.session.post(url, json=payload, timeout=15)
            if resp.status_code == 200:
                return True
            # Fallback if markdown error (e.g. unescaped character)
            if parse_mode:
                payload.pop("parse_mode", None)
                retry_resp = self.session.post(url, json=payload, timeout=15)
                return retry_resp.status_code == 200
            return False
        except Exception as e:
            logger.error(f"Failed to send Telegram message: {e}")
            return False

    def send_document(self, chat_id: Union[str, int], file_path: str, caption: Optional[str] = None) -> bool:
        """
        Uploads and sends a document (e.g. Daily PDF report) to the Telegram chat.
        """
        if not self.bot_token or not os.path.exists(file_path):
            return False

        url = f"{self.base_url}/sendDocument"
        data = {"chat_id": str(chat_id)}
        if caption:
            data["caption"] = caption

        try:
            with open(file_path, "rb") as f:
                files = {"document": f}
                resp = self.session.post(url, data=data, files=files, timeout=45)
                return resp.status_code == 200
        except Exception as e:
            logger.error(f"Failed to send Telegram document: {e}")
            return False

    def load_offset(self) -> int:
        """Loads persisted Telegram update offset so restarts don't replay old messages."""
        try:
            if self.offset_file and os.path.exists(self.offset_file):
                with open(self.offset_file, "r", encoding="utf-8") as f:
                    val = f.read().strip()
                    if val.isdigit():
                        return int(val)
        except Exception as e:
            logger.warning(f"Could not load Telegram offset: {e}")
        return 0

    def save_offset(self, offset: int):
        """Persists latest processed Telegram update offset."""
        if not self.offset_file or offset <= 0:
            return
        try:
            parent = os.path.dirname(os.path.abspath(self.offset_file))
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(self.offset_file, "w", encoding="utf-8") as f:
                f.write(str(offset))
        except Exception as e:
            logger.warning(f"Could not save Telegram offset: {e}")

    def find_daily_pdf(self) -> Optional[str]:
        """
        Finds the generated daily lead PDF report across candidate paths.
        """
        candidates = [self.pdf_report_path]
        if self._pipeline is not None and getattr(self._pipeline, "pdf_path", None):
            candidates.append(self._pipeline.pdf_path)
        candidates.extend(["reports/daily_lead_report.pdf", "daily_lead_report.pdf"])
        for p in candidates:
            if p and os.path.exists(p) and os.path.getsize(p) > 0:
                return p
        return None

    def generate_social_dm_pdf(self, city: Optional[str] = None) -> Optional[str]:
        """
        Generates a PDF report of real estate agents for manual Instagram/Facebook DMs.
        """
        if not os.path.exists(self.social_dm_csv_path):
            return None
        import csv
        leads = []
        try:
            with open(self.social_dm_csv_path, mode="r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for r in reader:
                    leads.append(r)
        except Exception as e:
            logger.error(f"Error reading social DM leads: {e}")
            return None

        if not leads:
            return None

        filtered = leads
        if city:
            clean_c = city.lower().split(",")[0].strip()
            city_leads = [l for l in leads if clean_c in (l.get("City") or "").lower()]
            if city_leads:
                filtered = city_leads

        recent = filtered[-25:]
        from src.reporter import PDFReporter
        return PDFReporter.generate_social_dm_report(
            leads=recent,
            output_path=self.social_dm_pdf_path,
            city=city or ""
        )

    def handle_message(self, chat_id: Union[str, int], text: str) -> str:
        """
        Parses commands and city names from incoming Telegram messages.
        """
        chat_id_str = str(chat_id)
        if not self.is_authorized(chat_id_str):
            return "⛔ Unauthorized access denied. This bot is private to its owner."

        clean_text = text.strip()

        # 1. /start and /help commands
        if clean_text in ("/start", "/help"):
            return (
                "👋 *Real Estate Lead Engine Bot*\n\n"
                "Control your autonomous lead generation and cold email outreach from anywhere!\n\n"
                "*Available Commands:*\n"
                "• Send any city name directly (e.g. `Chicago`, `Austin, TX`, `Miami`)\n"
                "• `/run <city>` — Trigger outreach for a specific city\n"
                "• `/status` — View current pipeline & database metrics\n"
                "• `/followup` — Trigger scheduled follow-up cycle\n"
                "• `/help` — Show this command menu"
            )

        # 2. /status command
        if clean_text == "/status":
            records = self.pipeline.db.get_records_for_report()
            total_leads = len(records)
            stages = {}
            for r in records:
                st = r.get("followup_stage", 0)
                stages[st] = stages.get(st, 0) + 1

            status_msg = (
                "📊 *Real Estate Engine Status:*\n"
                f"• Total Contacted Leads: {total_leads}\n"
                f"• Stage 0 (Initial Email): {stages.get(0, 0)}\n"
                f"• Stage 1 (Followup 1): {stages.get(1, 0)}\n"
                f"• Stage 2 (Followup 2): {stages.get(2, 0)}\n"
                f"• Stage 3 (Final Breakup): {stages.get(3, 0)}\n\n"
                "System is active and ready."
            )
            return status_msg

        # 3. /followup command
        if clean_text == "/followup":
            self.send_message(chat_id_str, "⏳ Checking database and dispatching scheduled follow-ups...")
            try:
                count = self.pipeline.run_followups(enforce_business_hours=False)
                return f"✅ Follow-up cycle complete: *{count} follow-up email(s) dispatched*."
            except Exception as e:
                return f"❌ Error running follow-ups: {str(e)}"

        # 4. /run <city> or raw city input
        city = clean_text
        if clean_text.lower().startswith("/run "):
            city = clean_text[5:].strip()

        # Basic validation: avoid running if someone typed unknown slash command
        if city.startswith("/"):
            return f"❓ Unknown command `{city}`. Type `/help` to see valid commands."

        if len(city) < 2:
            return "⚠️ Please enter a valid city name (e.g., `Chicago` or `Austin, TX`)."

        # Intermediate notification to user
        self.send_message(
            chat_id_str,
            f"🚀 Starting Lead Engine for *{city}*...\nSearching Google Maps, Instagram & Facebook. Please wait."
        )

        try:
            # Add to SheetManager and execute pipeline
            self.pipeline.sheet_manager.add_location(city)
            metrics: RunMetrics = self.pipeline.run()

            summary = (
                f"✅ *Completed {city} Outreach Run!*\n\n"
                f"• Locations Processed: {metrics.total_locations}\n"
                f"• Raw Leads Scraped: {metrics.total_scraped}\n"
                f"• Qualified (No Website): {metrics.total_filtered_no_website}\n"
                f"• Duplicate Skipped: {metrics.total_duplicates_skipped}\n"
                f"• Emails Dispatched: {metrics.total_emails_sent}\n"
            )

            # 1. Send Daily Email Outreach PDF report if available
            daily_pdf = self.find_daily_pdf()
            if daily_pdf and os.path.exists(daily_pdf):
                self.send_document(
                    chat_id_str,
                    daily_pdf,
                    caption=f"📄 Daily Lead Report - {city}"
                )

            # 2. Generate and Send Social DM Leads PDF report
            try:
                social_pdf = self.generate_social_dm_pdf(city=city)
                if social_pdf and os.path.exists(social_pdf):
                    self.send_document(
                        chat_id_str,
                        social_pdf,
                        caption=f"📱 Social Media DM Leads - {city}"
                    )
            except Exception as se:
                logger.warning(f"Could not generate social DM PDF: {se}")

            # 3. Append clickable social DM links to summary if any exist
            if os.path.exists(self.social_dm_csv_path):
                import csv
                city_clean = city.lower().split(",")[0].strip()
                social_for_city = []
                try:
                    with open(self.social_dm_csv_path, mode="r", encoding="utf-8") as f:
                        for row in csv.DictReader(f):
                            if city_clean in (row.get("City") or "").lower():
                                social_for_city.append(row)
                except Exception:
                    pass

                if social_for_city:
                    summary += f"\n📱 *Social Media DM Leads ({len(social_for_city)} found):*\n"
                    for idx, s in enumerate(social_for_city[-5:], 1):
                        s_name = s.get("Name") or "Realtor"
                        s_plat = s.get("Platform") or "Social"
                        s_url = s.get("Profile_URL") or ""
                        summary += f"{idx}. {s_name} ({s_plat}): {s_url}\n"
                    summary += "\n💡 *DM Pitch:* Tap links above and send preview pitch!"

            return summary
        except Exception as e:
            logger.error(f"Error during lead run for {city}: {e}")
            return f"❌ Error while running pipeline for {city}: {str(e)}"

    def _process_and_reply(self, chat_id: str, text: str):
        """Runs handle_message and dispatches the resulting summary reply."""
        with self._run_lock:
            reply_text = self.handle_message(chat_id, text)
        if reply_text:
            self.send_message(chat_id, reply_text)

    def wait_for_active_tasks(self, timeout: Optional[float] = None):
        """Waits for any background worker threads to finish (used in tests/shutdown)."""
        for t in list(self._active_threads):
            if t.is_alive():
                t.join(timeout=timeout)
        self._active_threads = [t for t in self._active_threads if t.is_alive()]

    def poll_once(self, offset: int = 0, async_tasks: bool = False) -> int:
        """
        Polls Telegram getUpdates endpoint once and processes any new messages.
        Returns the next offset value.
        """
        if not self.bot_token:
            return offset

        url = f"{self.base_url}/getUpdates"
        params = {"offset": offset, "timeout": 10}

        try:
            resp = self.session.get(url, params=params, timeout=20)
            if resp.status_code != 200:
                return offset

            data = resp.json()
            if not data.get("ok"):
                return offset

            updates = data.get("result", [])
            if not updates:
                return offset

            next_offset = offset
            for update in updates:
                update_id = update.get("update_id", 0)
                if update_id >= next_offset:
                    next_offset = update_id + 1

            # Persist offset immediately so restarts never re-trigger old city runs
            if next_offset > offset:
                self.save_offset(next_offset)

            for update in updates:
                msg = update.get("message", {})
                chat = msg.get("chat", {})
                chat_id = chat.get("id")
                text = msg.get("text", "")

                if chat_id and text:
                    clean_cmd = text.strip().lower()
                    is_quick_cmd = clean_cmd in ("/start", "/help", "/status")
                    if async_tasks and not is_quick_cmd:
                        t = threading.Thread(
                            target=self._process_and_reply,
                            args=(str(chat_id), text),
                            daemon=True
                        )
                        t.start()
                        self._active_threads.append(t)
                    else:
                        reply_text = self.handle_message(str(chat_id), text)
                        if reply_text:
                            self.send_message(str(chat_id), reply_text)

            return next_offset
        except Exception as e:
            logger.error(f"Polling error: {e}")
            return offset

    def run_polling(self, poll_interval: float = 1.0, stop_event: Optional[threading.Event] = None):
        """
        Continuous long-polling loop for receiving Telegram messages.
        """
        print("🤖 Telegram Lead Engine Bot is running and waiting for commands...")
        print(f"🔒 Whitelisted Chat ID(s): {', '.join(self.authorized_chat_ids) or 'NONE (Access restricted)'}")
        offset = self.load_offset()
        while True:
            if stop_event and stop_event.is_set():
                break
            try:
                offset = self.poll_once(offset=offset, async_tasks=True)
            except KeyboardInterrupt:
                print("\n🛑 Telegram Bot stopped by user.")
                break
            except Exception as e:
                logger.error(f"Unexpected error in poll loop: {e}")
            time.sleep(poll_interval)


if __name__ == "__main__":
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if not bot_token:
        print("❌ Error: TELEGRAM_BOT_TOKEN environment variable is missing.")
        print("💡 Create a bot with @BotFather on Telegram and set TELEGRAM_BOT_TOKEN.")
        sys.exit(1)

    if not chat_id:
        print("⚠️ Warning: TELEGRAM_CHAT_ID is not set. All incoming messages will be rejected.")
        print("💡 Message @userinfobot on Telegram to find your chat ID, then set TELEGRAM_CHAT_ID.")

    bot = TelegramLeadBot(bot_token=bot_token, authorized_chat_id=chat_id)
    bot.run_polling()
