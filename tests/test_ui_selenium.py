"""
DocuRecon AI — Automated UI Test Suite (Selenium WebDriver + Pytest)
Run locally against a running app (or auto-starts uvicorn on a free port):
    pytest tests/test_ui_selenium.py -v --html=reports/selenium_report.html --self-contained-html
"""

import os
import socket
import subprocess
import sys
import time
import pytest
import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_PO = "PO-SEL-2026-8888"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def base_url():
    """Reuse BASE_URL if provided (e.g. CI), else spawn a local FastAPI server."""
    external = os.environ.get("DOCURECON_BASE_URL")
    if external:
        yield external.rstrip("/")
        return

    port = _find_free_port()
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{ROOT}{os.pathsep}{existing_pp}" if existing_pp else ROOT
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 45
    while time.time() < deadline:
        try:
            if requests.get(f"{url}/api/health", timeout=2).status_code == 200:
                break
        except requests.RequestException:
            time.sleep(0.5)
    else:
        proc.terminate()
        raise RuntimeError("DocuRecon AI server failed to start within 45s.")

    yield url
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture(scope="module")
def driver(base_url):
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1440,960")
    browser = webdriver.Chrome(options=options)
    browser.get(base_url)
    yield browser
    browser.quit()


@pytest.fixture()
def wait(driver):
    return WebDriverWait(driver, 15)


def test_01_page_title_and_metrics_loaded(driver, wait):
    assert "DocuRecon" in driver.title
    wait.until(lambda d: d.find_element(By.ID, "mAudited").text.strip() not in ("", "--"))
    wait.until(lambda d: d.find_element(By.ID, "mHsCodes").text.strip() not in ("", "--"))
    wait.until(lambda d: d.find_element(By.ID, "mPorts").text.strip() not in ("", "--"))
    hs_text = driver.find_element(By.ID, "mHsCodes").text.replace(",", "")
    ports_text = driver.find_element(By.ID, "mPorts").text.replace(",", "")
    assert int(hs_text) >= 6000
    assert int(ports_text) >= 15000


def test_02_sample_document_reconcile_shows_verdict(driver, wait):
    sample_items = wait.until(
        lambda d: d.find_elements(By.CSS_SELECTOR, "#sampleList .doc-item")
    )
    assert len(sample_items) >= 1
    sample_items[0].click()
    wait.until(
        lambda d: d.find_element(By.ID, "wbActionTag").text.strip()
        not in ("", "READY")
    )
    verdict_tag = driver.find_element(By.ID, "wbActionTag").text.strip().upper()
    assert any(k in verdict_tag for k in ("HOLD", "APPROVE", "GREEN", "QUARANTINE", "FLAG", "REVIEW"))
    rows = driver.find_elements(By.CSS_SELECTOR, "#wbComparisonBody tr")
    assert len(rows) >= 5


def test_03_sap_idoc_json_panel_toggles(driver, wait):
    btn = wait.until(EC.element_to_be_clickable((By.ID, "btnShowSapJson")))
    btn.click()
    sap_panel = wait.until(EC.visibility_of_element_located((By.ID, "sapPanel")))
    assert sap_panel.is_displayed()
    wait.until(lambda d: "INVOIC02" in d.find_element(By.ID, "sapJsonBox").text)


def test_04_hs_classifier_positive_flow(driver, wait):
    tab = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, "button.nav-tab[data-view='classifier']")))
    tab.click()
    inp = wait.until(EC.visibility_of_element_located((By.ID, "hsClassifyInput")))
    inp.clear()
    inp.send_keys("Granular Urea 46% Nitrogen Fertilizer 50kg")
    driver.find_element(By.CSS_SELECTOR, "#hsClassifyForm button[type='submit']").click()
    wait.until(lambda d: "3102" in d.find_element(By.ID, "hsClassifyOutput").text)
    assert "3102" in driver.find_element(By.ID, "hsClassifyOutput").text


def test_05_hs_classifier_negative_empty_input_blocked(driver, wait):
    inp = wait.until(EC.visibility_of_element_located((By.ID, "hsClassifyInput")))
    inp.clear()
    is_valid = driver.execute_script("return arguments[0].checkValidity();", inp)
    validation_msg = driver.execute_script("return arguments[0].validationMessage;", inp)
    assert is_valid is False
    assert len(validation_msg) > 0


def test_06_hs_and_port_registry_live_filter(driver, wait):
    hs_box = wait.until(EC.visibility_of_element_located((By.ID, "hsSearchBox")))
    hs_box.clear()
    hs_box.send_keys("0207")
    wait.until(lambda d: "0207" in d.find_element(By.ID, "hsRegistryBody").text)

    port_box = wait.until(EC.visibility_of_element_located((By.ID, "portSearchBox")))
    port_box.clear()
    port_box.send_keys("Luanda")
    wait.until(lambda d: "AOLAD" in d.find_element(By.ID, "portRegistryBody").text)


def test_07_sap_po_create_verify_and_cleanup(driver, wait, base_url):
    tab = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, "button.nav-tab[data-view='pos']")))
    tab.click()
    form = wait.until(EC.visibility_of_element_located((By.ID, "poCreateForm")))

    fields = {
        "po_number": TEST_PO,
        "vendor_name": "Selenium QA Test Corp",
        "commodity": "Frozen Whole Poultry",
        "hs_code": "020712",
        "origin_locode": "BRSSZ",
        "destination_locode": "AEJEA",
    }
    try:
        for name, val in fields.items():
            el = form.find_element(By.NAME, name)
            el.clear()
            el.send_keys(val)
        driver.find_element(By.ID, "btnSavePo").click()
        wait.until(lambda d: TEST_PO in d.find_element(By.ID, "poListBody").text)
        assert TEST_PO in driver.find_element(By.ID, "poListBody").text
    finally:
        requests.delete(f"{base_url}/api/purchase-orders/{TEST_PO}", timeout=10)


def test_08_trade_copilot_drawer_open_ask_and_close(driver, wait):
    open_btn = wait.until(
        EC.element_to_be_clickable((By.XPATH, "//button[contains(., 'Trade Copilot')]"))
    )
    open_btn.click()
    inp = wait.until(EC.visibility_of_element_located((By.ID, "copilotInput")))
    inp.clear()
    inp.send_keys("Classify granular urea fertilizer")
    driver.find_element(By.CSS_SELECTOR, "#copilotForm button[type='submit']").click()
    wait.until(lambda d: "3102" in d.find_element(By.ID, "copilotMessages").text)
    close_btn = wait.until(
        EC.element_to_be_clickable((By.CSS_SELECTOR, "#copilotDrawer button"))
    )
    close_btn.click()
