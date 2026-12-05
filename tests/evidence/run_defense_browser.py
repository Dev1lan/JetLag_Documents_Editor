import json
import os
import re
import socket
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[2]
REPORT_TARGET = os.environ.get("JETLAG_BROWSER_REPORT_TARGET", "remaining")


class QwenFixture(BaseHTTPRequestHandler):
    requests = 0

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["model"] == "qwen3.8-27b"
        QwenFixture.requests += 1
        response = json.dumps({"choices": [{"message": {"content": json.dumps(
            {"indicators": [], "conflict": False, "reason": "Synthetic provider response"})}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_):
        pass


with TemporaryDirectory(prefix="defense-browser-") as work, ThreadingHTTPServer(("127.0.0.1", 0), QwenFixture) as model:
    thread = Thread(target=model.serve_forever, daemon=True)
    thread.start()
    env = os.environ | {"SBORSHCHIK_WORKSPACE": work, "LLM_MODEL": "qwen3.8-27b",
                        "LLM_ANALYSIS_STRATEGY": "full",
                        "LLM_BASE_URL": f"http://127.0.0.1:{model.server_port}/v1", "LLM_CACHE_DIR": work + "/cache"}
    with socket.socket() as available:
        available.bind(("127.0.0.1", 0))
        port = str(available.getsockname()[1])
    url = f"http://127.0.0.1:{port}"
    process = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", port,
                                "--log-level", "warning"], cwd=ROOT, env=env)
    try:
        until = time.monotonic() + 10
        while True:
            try:
                with urlopen(url + "/api/status", timeout=1):
                    break
            except OSError:
                if time.monotonic() > until or process.poll() is not None:
                    raise
                time.sleep(0.1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None)
            page = browser.new_page(accept_downloads=True)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(url)
            page.locator("#fileInput").set_input_files(sorted((ROOT / "fixtures/demo").glob("*.txt")))
            page.locator("#uploadBtn").click()
            expect(page.locator("#uploadMsg")).to_contain_text("Файлов: 5")
            page.locator("#backendSel").select_option("openai_compat")
            page.locator("#analysisDate").fill("2026-12-05")
            page.locator("#referenceSettings summary").click()
            page.locator("#referenceFile").fill("01-reference.txt")
            page.locator("#referenceClause").fill("3.2")
            page.locator("#referenceConfirmed").check()
            page.locator("#runBtn").click()
            expect(page.locator("#runMsg")).to_contain_text("Анализ завершён")
            assert QwenFixture.requests > 0
            calls = QwenFixture.requests
            page.locator("[data-tab=collisions]").click()
            expect(page.locator("#fileReview")).to_contain_text("из 5")
            expect(page.locator("#indDetail")).to_contain_text("Почему это не конфликт")
            expect(page.locator("#indDetail").get_by_text("Паспорт проверки").first).to_be_visible()
            page.locator("#acceptAllBtn").click()
            expect(page.locator("#toast")).to_contain_text("Принято предложений: 2")
            if REPORT_TARGET == "new":
                cards = page.request.get(url + "/api/conflicts").json()
                card = next(c for c in cards if c["target_claim"] and
                            any(side and side["filename"] == "02-regulation.txt"
                                for side in (c["claim_a_obj"], c["claim_b_obj"])))
                target = next(side for side in (card["claim_a_obj"], card["claim_b_obj"])
                              if side["claim_id"] == card["target_claim"])
                response = page.request.post(url + f"/api/conflicts/{card['conflict_id']}/decision", data={
                    "action": "edit", "claim_id": target["claim_id"], "whole_quote": True,
                    "value": target["quote"].replace("24 месяца.", "12 месяцев. Для насоса Н-1 модификации Б "
                                                     "в штатном режиме интервал периодического контроля "
                                                     "составляет 36 месяцев."),
                })
                assert response.ok, response.text()
            page.locator("#applyAllBtn").click()
            expect(page.locator("#modalBox")).to_contain_text("Результаты записи правок")
            page.locator("#mClose").click()
            page.locator("[data-tab=docs]").click()
            page.reload()
            link = page.get_by_role("link", name="Скачать исправленный файл (TXT)").first
            expect(link).to_be_visible()
            with page.expect_download() as downloaded:
                link.click()
            assert "12 месяцев" in Path(downloaded.value.path()).read_text(encoding="utf-8")
            page.locator("[data-tab=dashboard]").click()
            expect(page.locator("#recheckMode")).to_have_value("openai_compat")
            page.locator("#recheckMode").select_option("rules")
            page.locator("#recheckBtn").click()
            expect(page.locator("#recheckMsg")).to_contain_text(
                "осталось 2" if REPORT_TARGET == "new" else "осталось 1")
            expect(page.locator("#recheckMsg")).to_contain_text("Без ИИ")
            expect(page.locator("#changes")).to_contain_text("Устранено")
            report = page.request.get(url + "/api/recheck/report").json()
            assert report["summary"] == {"fixed": 2, "remaining": 1, "new": int(REPORT_TARGET == "new"), "unchecked": 0}
            target_card, = report[REPORT_TARGET]
            rechecked_id = target_card["open_url"].split("/")[-1]
            page.locator(f"#ch-{REPORT_TARGET} button[data-open]").click()
            expect(page.locator("#tab-collisions")).to_be_visible()
            expect(page.locator(f"#c-{rechecked_id}")).to_have_class(re.compile("flash-card"))
            if REPORT_TARGET == "new":
                expect(page.locator(f"#c-{rechecked_id}")).to_contain_text("36 месяцев")
                assert QwenFixture.requests == calls and not errors, errors
                print("Chromium: new conflict opened directly in the review of corrected copies.")
                browser.close()
                sys.exit(0)
            expect(page.locator("#indDetail")).to_contain_text("Не указана модификация")
            change = page.locator("#indDetail button[data-act=edit]").first
            change.click()
            page.locator("#mClaim").select_option(label=next(
                t for t in page.locator("#mClaim option").all_text_contents() if "24 месяца" in t))
            page.locator("#mWholeQuote").check()
            old_quote = page.locator("#mValue").input_value()
            page.locator("#mValue").fill(old_quote.replace("Н-1 в", "Н-1 модификации А в").replace("24 месяца", "12 месяцев"))
            page.locator("#mOk").click()
            expect(page.locator("#toast")).to_contain_text("изменена")
            page.locator("#applyAllBtn").click()
            expect(page.locator("#modalBox")).to_contain_text("12 месяцев")
            page.locator("#mClose").click()
            page.locator("[data-tab=dashboard]").click()
            expect(page.locator("#recheckMode")).to_have_value("rules")
            page.locator("#recheckBtn").click()
            expect(page.locator("#recheckMsg")).to_contain_text("Коллизии не обнаружены")
            page.locator("[data-tab=collisions]").click()
            expect(page.locator("#reviewDoc")).to_contain_text("01-reference.txt")
            label = next(t for t in page.locator("#reviewDoc option").all_text_contents() if "01-reference.txt" in t)
            page.locator("#reviewDoc").select_option(label=label.strip())
            page.locator("#finishFile").click()
            page.locator("#referenceConfirm summary").click()
            page.locator("#confirmScope").check()
            page.locator("#saveReference").click()
            expect(page.locator("#savedReferences")).to_contain_text("12 месяцев")
            page.locator("[data-tab=sessions]").click()
            expect(page.locator("#sessionsTbl")).to_contain_text("Продолжение #1")
            expect(page.locator("#sessionsTbl")).to_contain_text("С ИИ — qwen3.8-27b")
            previous = page.request.get(url + "/api/sessions/1").json()
            assert len(previous["decisions"]) == 2 and previous["dashboard"]["verification"]["remaining"] == 1
            for name in ("docs", "collisions", "journal", "dashboard", "catalog", "viewer", "sessions", "quality"):
                page.locator(f"[data-tab={name}]").click()
                expect(page.locator(f"#tab-{name}")).to_be_visible()
            assert QwenFixture.requests == calls and not errors, errors
            print(f"Chromium: first Qwen-compatible pass, {calls} local requests; 2 copies, restored download, "
                  "rules recheck, second edit without upload, 0 remaining, file review and reference saved, archived history verified.")
            browser.close()
    finally:
        process.terminate()
        process.wait(timeout=10)
        model.shutdown()
