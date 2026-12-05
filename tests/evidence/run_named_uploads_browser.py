"""Reproduce the named-upload acceptance flow against a freshly started app."""
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[2]
FILES = sorted((ROOT / "fixtures" / "demo").glob("*.txt"))
NAMES = ("RRJ‑95 · исходный", "RRJ‑95 · исправленный")


def main():
    with TemporaryDirectory(prefix="named-uploads-") as work, socket.socket() as available:
        available.bind(("127.0.0.1", 0))
        port = str(available.getsockname()[1])
        available.close()
        env = os.environ | {"SBORSHCHIK_WORKSPACE": work, "LLM_BACKEND": "rules"}
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", port,
                                   "--log-level", "warning"], cwd=ROOT, env=env)
        try:
            url = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + 10
            while True:
                try:
                    with urlopen(url + "/api/status", timeout=1):
                        break
                except OSError:
                    if server.poll() is not None or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None)
                page = browser.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(url)
                selector = page.locator("#corpusSel")
                expect(selector.locator("option").first).to_be_attached()
                ids = []
                for name in NAMES:
                    page.get_by_label("Выбрать файлы комплекта").set_input_files(FILES)
                    page.get_by_label("Название комплекта").fill(name)
                    page.get_by_role("button", name="Загрузить комплект").click()
                    expect(page.get_by_role("status").filter(has_text=name)).to_be_visible()
                    ids.append(selector.input_value())
                assert ids[0] != ids[1] and all(i.startswith("uploads/") for i in ids)

                page.reload()
                for ident, name in zip(ids, NAMES):
                    expect(selector.locator(f'option[value="{ident}"]')).to_contain_text(name)

                heading = page.locator("#documentsHeading")
                for index, (ident, name) in enumerate(zip(ids, NAMES)):
                    selector.select_option(ident)
                    if index:
                        expect(heading).to_contain_text(NAMES[0])
                    page.get_by_role("button", name="Запустить анализ").click()
                    expect(heading).to_have_text(f"Документы последнего анализа — {name}")
                    expect(page.locator("#docsTbl tr[data-doc]")).to_have_count(len(FILES))
                page.locator('[data-tab="sessions"]').click()
                for name in NAMES:
                    expect(page.locator("#sessionsTbl tr").filter(has_text=name)).to_have_count(1)
                page.locator('[data-tab="docs"]').click()
                selector.select_option("privacy-demo")
                expect(page.locator("#privacyDemoHint")).to_be_visible()
                page.locator("#runBtn").click()
                expect(page.locator("#runMsg")).to_contain_text("Персональные данные обезличены")
                expect(page.locator("#runMsg").get_by_role("link", name="Скачать обезличенный JSON")).to_be_visible()
                report = page.request.get(url + "/api/export/json")
                assert report.ok
                docs = report.json()["documents"]
                assert len(docs) == 2
                emails = [set(re.findall(r"\[PII_EMAIL_[a-f0-9]{24}\]", doc["text"])) for doc in docs]
                assert len(emails[0] & emails[1]) == 1
                assert len(emails[0] | emails[1]) == 2
                raw_values = ("pii.control@example.org", "sample.office@example.org",
                              "Иванов Иван Иванович", "345-67-89", "4510 123456", "123-456-789 00")
                assert all(value not in report.text() for value in raw_values)
                assert not errors, errors
                print("Chromium: named uploads, history and stable privacy labels in the public JSON verified.")
                browser.close()
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    main()
