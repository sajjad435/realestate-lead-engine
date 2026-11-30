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
        mock_send_doc.assert_called_once_with("999888777", str(pdf_file), caption="📄 Daily Lead Report - Austin, TX")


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
