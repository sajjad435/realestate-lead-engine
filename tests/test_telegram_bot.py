import os
import pytest
from unittest.mock import MagicMock, patch
from src.telegram_bot import TelegramLeadBot
from src.pipeline import RunMetrics

@pytest.fixture
def mock_pipeline():
    pipeline = MagicMock()
    pipeline.db = MagicMock()
    pipeline.db.get_records_for_report.return_value = [
        {"name": "Agent 1", "city": "Chicago", "email": "a1@test.com", "source": "Google Maps", "followup_stage": 0},
        {"name": "Agent 2", "city": "Chicago", "email": "a2@test.com", "source": "Instagram", "followup_stage": 1},
    ]
    pipeline.sheet_manager = MagicMock()
    metrics = RunMetrics(
        total_locations=1,
        total_scraped=10,
        total_filtered_no_website=4,
        total_duplicates_skipped=1,
        total_emails_sent=3
    )
    pipeline.run.return_value = metrics
    pipeline.run_followups.return_value = 2
    return pipeline


def test_telegram_bot_authorization(mock_pipeline):
    bot = TelegramLeadBot(
        bot_token="fake_token_123",
        authorized_chat_id="999888777",
        pipeline=mock_pipeline
    )
    
    # Authorized user
    assert bot.is_authorized("999888777") is True
    assert bot.is_authorized(999888777) is True

    # Unauthorized user
    assert bot.is_authorized("111222333") is False
    unauth_response = bot.handle_message(chat_id="111222333", text="Chicago")
    assert "Unauthorized" in unauth_response
    mock_pipeline.run.assert_not_called()


def test_telegram_bot_start_and_help(mock_pipeline):
    bot = TelegramLeadBot(
        bot_token="fake_token_123",
        authorized_chat_id="999888777",
        pipeline=mock_pipeline
    )
    res_start = bot.handle_message(chat_id="999888777", text="/start")
    assert "Real Estate Lead Engine" in res_start
    assert "/run" in res_start
    assert "/status" in res_start

    res_help = bot.handle_message(chat_id="999888777", text="/help")
    assert "Commands" in res_help


def test_telegram_bot_status_command(mock_pipeline):
    bot = TelegramLeadBot(
        bot_token="fake_token_123",
        authorized_chat_id="999888777",
        pipeline=mock_pipeline
    )
    res = bot.handle_message(chat_id="999888777", text="/status")
    assert "Engine Status" in res
    assert "Total Contacted Leads: 2" in res


def test_telegram_bot_followup_command(mock_pipeline):
    bot = TelegramLeadBot(
        bot_token="fake_token_123",
        authorized_chat_id="999888777",
        pipeline=mock_pipeline
    )
    res = bot.handle_message(chat_id="999888777", text="/followup")
    mock_pipeline.run_followups.assert_called_once()
    assert "2 follow-up email(s) dispatched" in res


def test_telegram_bot_run_city_bare_string(mock_pipeline, tmp_path):
    pdf_file = tmp_path / "daily_lead_report.pdf"
    pdf_file.write_text("dummy pdf content")

    bot = TelegramLeadBot(
        bot_token="fake_token_123",
        authorized_chat_id="999888777",
        pipeline=mock_pipeline,
        pdf_report_path=str(pdf_file)
    )

    with patch.object(bot, "send_message") as mock_send_msg, \
         patch.object(bot, "send_document") as mock_send_doc:
        res = bot.handle_message(chat_id="999888777", text="Austin, TX")

        # 1. Location added to sheet manager
        mock_pipeline.sheet_manager.add_location.assert_called_once_with("Austin, TX")
        # 2. Pipeline executed
        mock_pipeline.run.assert_called_once()
        # 3. Intermediate progress msg sent
        mock_send_msg.assert_any_call("999888777", "🚀 Starting Lead Engine for *Austin, TX*...\nSearching Google Maps, Instagram & Facebook. Please wait.")
        # 4. Final summary metrics returned
        assert "Completed Austin, TX" in res
        assert "Emails Dispatched: 3" in res
        # 5. PDF Report dispatched
        mock_send_doc.assert_any_call("999888777", str(pdf_file), caption="📄 Daily Lead Report - Austin, TX")


def test_telegram_bot_run_city_with_slash_command(mock_pipeline):
    bot = TelegramLeadBot(
        bot_token="fake_token_123",
        authorized_chat_id="999888777",
        pipeline=mock_pipeline
    )
    with patch.object(bot, "send_message") as mock_send_msg:
        res = bot.handle_message(chat_id="999888777", text="/run Miami")
        mock_pipeline.sheet_manager.add_location.assert_called_once_with("Miami")
        mock_pipeline.run.assert_called_once()
        assert "Completed Miami" in res


def test_telegram_bot_send_message_http():
    bot = TelegramLeadBot(bot_token="test_tok", authorized_chat_id="123")
    with patch("requests.Session.post") as mock_post:
        mock_post.return_value.status_code = 200
        mock_post.return_value.json.return_value = {"ok": True}

        success = bot.send_message(123, "Hello from test")
        assert success is True
        mock_post.assert_called_once()
        call_url = mock_post.call_args[0][0]
        assert "api.telegram.org/bottest_tok/sendMessage" in call_url


def test_telegram_bot_poll_once_dispatches():
    bot = TelegramLeadBot(bot_token="test_tok", authorized_chat_id="123")
    fake_updates = {
        "ok": True,
        "result": [
            {
                "update_id": 101,
                "message": {
                    "chat": {"id": 123},
                    "text": "/status"
                }
            }
        ]
    }
    with patch("requests.Session.get") as mock_get, \
         patch.object(bot, "handle_message") as mock_handle, \
         patch.object(bot, "send_message") as mock_send:
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = fake_updates
        mock_handle.return_value = "Status OK"

        next_offset = bot.poll_once(offset=0)
        assert next_offset == 102
        mock_handle.assert_called_once_with("123", "/status")
        mock_send.assert_called_once_with("123", "Status OK")


def test_telegram_bot_lazy_pipeline_initialization_uses_app_config(monkeypatch):
    monkeypatch.setenv("DRY_RUN", "False")
    monkeypatch.setenv("SENDER_NAME", "Sajjad Wali")
    monkeypatch.setenv("SENDER_EMAIL", "sajjadwali257@gmail.com")
    monkeypatch.setenv("SENDER_APP_PASSWORD", "secret123")
    monkeypatch.setenv("PORTFOLIO_URL", "https://sajjad-wali-portfolio.vercel.app/")

    bot = TelegramLeadBot(bot_token="test_tok", authorized_chat_id="123")
    pipe = bot.pipeline
    # Must use config values, NOT hardcoded dry_run=True or Hamzha!
    assert pipe.dry_run is False
    assert pipe.emailer.dry_run is False
    assert pipe.emailer.sender_name == "Sajjad Wali"
    assert pipe.emailer.sender_email == "sajjadwali257@gmail.com"
    assert pipe.emailer.portfolio_url == "https://sajjad-wali-portfolio.vercel.app/"


def test_telegram_bot_dispatches_social_dm_report(mock_pipeline, tmp_path):
    pdf_file = tmp_path / "daily_lead_report.pdf"
    pdf_file.write_text("daily report")
    social_file = tmp_path / "social_dm_leads.csv"
    social_file.write_text("Name,Platform,City,Profile_URL\nAgent John,Instagram,Austin,https://instagram.com/agentjohn\n")

    bot = TelegramLeadBot(
        bot_token="fake_token_123",
        authorized_chat_id="999888777",
        pipeline=mock_pipeline,
        pdf_report_path=str(pdf_file),
        social_dm_csv_path=str(social_file)
    )

    with patch.object(bot, "send_message") as mock_send_msg, \
         patch.object(bot, "send_document") as mock_send_doc, \
         patch.object(bot, "generate_social_dm_pdf") as mock_gen_pdf:
        mock_gen_pdf.return_value = str(tmp_path / "social_dm_report.pdf")
        (tmp_path / "social_dm_report.pdf").write_text("social pdf")

        res = bot.handle_message(chat_id="999888777", text="Austin")

        # Must send daily lead report AND social dm report
        captions = [call.kwargs.get("caption") or (call.args[2] if len(call.args) > 2 else "") for call in mock_send_doc.call_args_list]
        assert any("Daily Lead Report" in c for c in captions)
        assert any("Social Media DM" in c for c in captions)


def test_telegram_bot_persists_offset_across_restarts(tmp_path):
    offset_file = tmp_path / ".telegram_offset"
    bot1 = TelegramLeadBot(
        bot_token="test_tok",
        authorized_chat_id="123",
        offset_file=str(offset_file)
    )
    fake_updates = {
        "ok": True,
        "result": [
            {
                "update_id": 500,
                "message": {"chat": {"id": 123}, "text": "/status"}
            }
        ]
    }
    with patch("requests.Session.get") as mock_get, \
         patch.object(bot1, "handle_message", return_value="OK"), \
         patch.object(bot1, "send_message"):
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = fake_updates
        next_offset = bot1.poll_once(offset=0)
        assert next_offset == 501

    # New bot instance must load saved offset 501 automatically
    bot2 = TelegramLeadBot(
        bot_token="test_tok",
        authorized_chat_id="123",
        offset_file=str(offset_file)
    )
    assert bot2.load_offset() == 501


def test_telegram_bot_async_city_run_does_not_block_polling(mock_pipeline, tmp_path):
    import threading
    import time

    started = threading.Event()
    release = threading.Event()

    def slow_run():
        started.set()
        release.wait(timeout=2.0)
        return RunMetrics(total_locations=1, total_scraped=5, total_filtered_no_website=1, total_duplicates_skipped=0, total_emails_sent=1)

    mock_pipeline.run.side_effect = slow_run
    bot = TelegramLeadBot(
        bot_token="test_tok",
        authorized_chat_id="123",
        pipeline=mock_pipeline,
        offset_file=str(tmp_path / ".telegram_offset")
    )
    fake_updates = {
        "ok": True,
        "result": [
            {"update_id": 600, "message": {"chat": {"id": 123}, "text": "Dhanbaad"}}
        ]
    }
    with patch("requests.Session.get") as mock_get, \
         patch.object(bot, "send_message") as mock_send, \
         patch.object(bot, "send_document"):
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = fake_updates

        t0 = time.time()
        next_offset = bot.poll_once(offset=0, async_tasks=True)
        elapsed = time.time() - t0

        # poll_once must return immediately (< 0.5s) while slow_run is still executing in background
        assert next_offset == 601
        assert elapsed < 0.5
        assert started.wait(timeout=1.0)
        release.set()
        bot.wait_for_active_tasks(timeout=2.0)
        assert any("Completed Dhanbaad" in (c.args[1] if len(c.args) > 1 else "") for c in mock_send.call_args_list)

