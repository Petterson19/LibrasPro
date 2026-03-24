#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Libras_Opportunities_Scraper.py
================================
Finds paid LIBRAS interpreter opportunities across Brazil:
public tenders, freelance platforms, cultural notices, NGO calls,
city-hall procurement portals, and job boards.

Usage:
    python Libras_Opportunities_Scraper.py --region RS --days 30
    python Libras_Opportunities_Scraper.py --region "Rio Grande do Sul" --days 15
    python Libras_Opportunities_Scraper.py --region "RS,SC,PR" --days 30 --email you@gmail.com
    python Libras_Opportunities_Scraper.py --daily          # run once then schedule
"""

import argparse
import csv
import json
import logging
import os
import re
import smtplib
import time
import urllib.robotparser
from datetime import datetime, timedelta
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.parse import quote_plus, urljoin, urlparse

import pandas as pd
import requests
import schedule
from bs4 import BeautifulSoup

# ── Optional / graceful imports ───────────────────────────────────────────────
try:
    import undetected_chromedriver as uc
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait
    SELENIUM_AVAILABLE = True
except ImportError:
    SELENIUM_AVAILABLE = False
    logging.warning("undetected-chromedriver not installed – JS-heavy pages will be skipped.")

try:
    from serpapi import GoogleSearch as SerpSearch
    SERPAPI_AVAILABLE = True
except ImportError:
    SERPAPI_AVAILABLE = False

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    handlers=[logging.StreamHandler()],
)
log = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# CONFIGURATION  (edit here or pass via env variables)
# ─────────────────────────────────────────────────────────────────────────────
CONFIG = {
    # SerpAPI key – optional. Get one at https://serpapi.com (free tier available)
    "SERPAPI_KEY": os.getenv("SERPAPI_KEY", ""),
    # Email config – optional
    "EMAIL_FROM": os.getenv("EMAIL_FROM", ""),
    "EMAIL_PASSWORD": os.getenv("EMAIL_PASSWORD", ""),
    "SMTP_SERVER": os.getenv("SMTP_SERVER", "smtp.gmail.com"),
    "SMTP_PORT": int(os.getenv("SMTP_PORT", "587")),
    # Request settings
    "REQUEST_DELAY_MIN": 2,   # seconds
    "REQUEST_DELAY_MAX": 5,
    "REQUEST_TIMEOUT": 20,
    # Payment threshold (R$/hour or R$/event) for highlighting
    "MIN_HOURLY_RATE": 80,
    "MIN_EVENT_RATE": 500,
    # Output folder
    "OUTPUT_DIR": "output",
}

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

LIBRAS_KEYWORDS = [
    "intérprete de libras",
    "intérprete libras",
    "intérprete de LIBRAS",
    "intérprete de língua de sinais",
    "tradutor libras",
    "intérprete em libras",
    "LIBRAS intérprete",
    "tradutor/intérprete de Libras",
    "interprete de libras",   # accent-free fallback
    "interprete libras",
]

PAYMENT_PATTERNS = [
    # "R$ 1.500,00" or "R$1500"
    r"R\$\s*[\d.,]+",
    # salary mentions
    r"sal[aá]rio[^\n]{0,60}R\$\s*[\d.,]+",
    r"remunera[çc][aã]o[^\n]{0,60}R\$\s*[\d.,]+",
    # hourly rate
    r"R\$\s*[\d.,]+\s*/\s*hora",
    r"[\d.,]+\s*reais\s*/\s*hora",
    # event / cache
    r"cach[êe][^\n]{0,60}R\$\s*[\d.,]+",
    r"pro\s*labore[^\n]{0,60}R\$\s*[\d.,]+",
    r"honor[aá]rios[^\n]{0,60}R\$\s*[\d.,]+",
    r"valor total[^\n]{0,60}R\$\s*[\d.,]+",
    r"valor\s+do\s+contrato[^\n]{0,60}R\$\s*[\d.,]+",
    # plain numeric with BRL hint
    r"pagamento[^\n]{0,60}R\$\s*[\d.,]+",
]

REGION_MAP = {
    # States
    "AC": "Acre", "AL": "Alagoas", "AP": "Amapá", "AM": "Amazonas",
    "BA": "Bahia", "CE": "Ceará", "DF": "Distrito Federal",
    "ES": "Espírito Santo", "GO": "Goiás", "MA": "Maranhão",
    "MT": "Mato Grosso", "MS": "Mato Grosso do Sul", "MG": "Minas Gerais",
    "PA": "Pará", "PB": "Paraíba", "PR": "Paraná", "PE": "Pernambuco",
    "PI": "Piauí", "RJ": "Rio de Janeiro", "RN": "Rio Grande do Norte",
    "RS": "Rio Grande do Sul", "RO": "Rondônia", "RR": "Roraima",
    "SC": "Santa Catarina", "SP": "São Paulo", "SE": "Sergipe",
    "TO": "Tocantins",
    # Common city names (normalised)
    "PORTO ALEGRE": "Porto Alegre",
    "FLORIANÓPOLIS": "Florianópolis",
    "CURITIBA": "Curitiba",
    "SÃO PAULO": "São Paulo",
    "RIO DE JANEIRO": "Rio de Janeiro",
    "BRASIL": "Brasil",
    "BRAZIL": "Brasil",
    "NACIONAL": "Brasil",
}

OPPORTUNITY_COLUMNS = [
    "title", "url", "region", "pub_date", "deadline",
    "excerpt", "payment_raw", "payment_value_brl",
    "type", "source", "above_threshold", "scraped_at",
]

# ─────────────────────────────────────────────────────────────────────────────
# UTILITIES
# ─────────────────────────────────────────────────────────────────────────────

def normalise_region(raw: str) -> list[str]:
    """Return a list of normalised region strings from the user input."""
    parts = [p.strip() for p in raw.split(",")]
    result = []
    for p in parts:
        key = p.upper()
        if key in REGION_MAP:
            result.append(REGION_MAP[key])
        else:
            result.append(p.strip().title())
    return result


def get_session() -> requests.Session:
    """Build a reusable requests.Session with browser-like headers."""
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def polite_get(session: requests.Session, url: str, **kwargs) -> requests.Response | None:
    """GET with delay + error handling. Returns None on failure."""
    delay = CONFIG["REQUEST_DELAY_MIN"] + (
        (CONFIG["REQUEST_DELAY_MAX"] - CONFIG["REQUEST_DELAY_MIN"])
        * (hash(url) % 100) / 100
    )
    time.sleep(delay)
    try:
        resp = session.get(url, timeout=CONFIG["REQUEST_TIMEOUT"], **kwargs)
        resp.raise_for_status()
        return resp
    except requests.RequestException as exc:
        log.warning("GET failed [%s]: %s", url, exc)
        return None


def robots_allowed(url: str) -> bool:
    """Check robots.txt. Returns True if scraping is allowed or file unreachable."""
    parsed = urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    rp = urllib.robotparser.RobotFileParser()
    rp.set_url(robots_url)
    try:
        rp.read()
        return rp.can_fetch(HEADERS["User-Agent"], url)
    except Exception:
        return True  # if robots.txt unreadable, assume allowed


def extract_payment(text: str) -> tuple[str, float]:
    """
    Try to find payment information in text.
    Returns (raw_match, numeric_value_in_BRL).
    """
    if not text:
        return ("", 0.0)
    matches = []
    for pat in PAYMENT_PATTERNS:
        found = re.findall(pat, text, re.IGNORECASE)
        matches.extend(found)
    if not matches:
        return ("", 0.0)
    raw = " | ".join(dict.fromkeys(m.strip() for m in matches))  # deduplicate
    # Extract first numeric value for sorting
    nums = re.findall(r"[\d]+[.,][\d]+|[\d]+", raw.replace(".", "").replace(",", "."))
    value = float(nums[0]) if nums else 0.0
    return (raw, value)


def is_above_threshold(payment_value: float, text: str) -> bool:
    """Flag opportunities paying well (above configured thresholds)."""
    if payment_value >= CONFIG["MIN_HOURLY_RATE"]:
        # Check if context is hourly
        if re.search(r"/hora|por hora|hourly", text, re.IGNORECASE):
            return True
    if payment_value >= CONFIG["MIN_EVENT_RATE"]:
        return True
    return False


def excerpt_snippet(text: str, max_chars: int = 400) -> str:
    """Return a snippet of text centred on the first LIBRAS keyword match."""
    text_lower = text.lower()
    for kw in LIBRAS_KEYWORDS:
        idx = text_lower.find(kw.lower())
        if idx != -1:
            start = max(0, idx - 80)
            end = min(len(text), idx + max_chars)
            snippet = text[start:end].strip()
            return re.sub(r"\s+", " ", snippet)
    return text[:max_chars].strip()


def date_threshold(days: int) -> datetime:
    return datetime.now() - timedelta(days=days)


def make_output_dir():
    os.makedirs(CONFIG["OUTPUT_DIR"], exist_ok=True)


def soup_get(session, url) -> BeautifulSoup | None:
    resp = polite_get(session, url)
    if resp is None:
        return None
    return BeautifulSoup(resp.text, "html.parser")


# ─────────────────────────────────────────────────────────────────────────────
# SELENIUM HELPER
# ─────────────────────────────────────────────────────────────────────────────

def get_driver():
    """Return an undetected Chrome WebDriver instance."""
    if not SELENIUM_AVAILABLE:
        return None
    options = uc.ChromeOptions()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-blink-features=AutomationControlled")
    try:
        driver = uc.Chrome(options=options)
        return driver
    except Exception as exc:
        log.warning("Could not start Chrome driver: %s", exc)
        return None


def selenium_get_text(url: str, wait_selector: str = "body", timeout: int = 15) -> str:
    """Use Selenium to load a page and return its visible text."""
    driver = get_driver()
    if not driver:
        return ""
    try:
        driver.get(url)
        WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, wait_selector))
        )
        return driver.find_element(By.TAG_NAME, "body").text
    except Exception as exc:
        log.warning("Selenium failed on %s: %s", url, exc)
        return ""
    finally:
        driver.quit()


# ─────────────────────────────────────────────────────────────────────────────
# GOOGLE SEARCH  (via SerpAPI or fallback HTML scraping)
# ─────────────────────────────────────────────────────────────────────────────

def build_google_queries(regions: list[str]) -> list[str]:
    """
    Build a diverse set of targeted Google search queries
    using advanced operators for maximum coverage.
    """
    queries = []
    base_kw = (
        '"intérprete de libras" OR "intérprete libras" OR '
        '"tradutor libras" OR "intérprete de língua de sinais"'
    )
    intent_kw = (
        "edital OR vaga OR oportunidade OR credenciamento OR licitação OR "
        '"R$" OR salário OR cachê OR honorários OR contratação'
    )
    gov_op = "site:.gov.br"

    for region in regions:
        queries += [
            # General paid opportunities
            f'({base_kw}) "{region}" ({intent_kw})',
            # Government sites
            f'{gov_op} "libras" intérprete "{region}"',
            # City halls
            f'site:prefeitura.rs.gov.br OR site:*.prefeitura.* "libras" intérprete edital',
            # Concursos
            f'"concurso público" "intérprete de libras" "{region}" 2025 OR 2026',
            # NGO / Fundações
            f'(ONG OR fundação OR instituto) "intérprete libras" "{region}" edital OR vaga',
            # Cultural notices
            f'"edital" "libras" (prefeitura OR município OR secretaria) "{region}"',
            # Events
            f'"intérprete de libras" (evento OR congresso OR seminário) "{region}" cachê OR pagamento',
            # Procurement
            f'site:pncp.gov.br "libras" "{region}"',
            f'site:compras.gov.br "libras"',
        ]
    return queries


def advanced_google_search(
    queries: list[str],
    session: requests.Session,
    max_results_per_query: int = 10,
) -> list[dict]:
    """
    Execute Google searches.
    Prefers SerpAPI when key available; falls back to scraping Google.
    """
    results = []

    for query in queries:
        log.info("  Google search: %s", query[:80])
        if SERPAPI_AVAILABLE and CONFIG["SERPAPI_KEY"]:
            results += _serpapi_search(query, max_results_per_query)
        else:
            results += _google_html_search(query, session, max_results_per_query)
        time.sleep(CONFIG["REQUEST_DELAY_MIN"])

    return results


def _serpapi_search(query: str, num: int = 10) -> list[dict]:
    """Query Google via SerpAPI and return raw result dicts."""
    try:
        search = SerpSearch({
            "q": query,
            "hl": "pt-br",
            "gl": "br",
            "num": num,
            "api_key": CONFIG["SERPAPI_KEY"],
        })
        data = search.get_dict()
        organic = data.get("organic_results", [])
        out = []
        for r in organic:
            out.append({
                "title": r.get("title", ""),
                "url": r.get("link", ""),
                "snippet": r.get("snippet", ""),
                "source": "Google/SerpAPI",
            })
        return out
    except Exception as exc:
        log.warning("SerpAPI error: %s", exc)
        return []


def _google_html_search(query: str, session: requests.Session, num: int = 10) -> list[dict]:
    """
    Scrape Google search results page.
    NOTE: Google may block this; use SerpAPI for production reliability.
    """
    url = (
        f"https://www.google.com/search?q={quote_plus(query)}"
        f"&num={num}&hl=pt-BR&gl=BR"
    )
    resp = polite_get(session, url)
    if resp is None:
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    items = []
    # Google result cards use <div class="g"> or <div data-hveid>
    for g in soup.select("div.g, div[data-hveid]"):
        a_tag = g.find("a", href=True)
        if not a_tag:
            continue
        href = a_tag["href"]
        if not href.startswith("http"):
            continue
        title_tag = g.find("h3")
        title = title_tag.get_text(" ", strip=True) if title_tag else href
        snippet_tag = g.select_one("div[data-sncf], span.aCOpRe, div.VwiC3b")
        snippet = snippet_tag.get_text(" ", strip=True) if snippet_tag else ""
        items.append({
            "title": title,
            "url": href,
            "snippet": snippet,
            "source": "Google/HTML",
        })
    return items


# ─────────────────────────────────────────────────────────────────────────────
# DEDICATED SCRAPERS — PUBLIC TENDERS / CONCURSOS
# ─────────────────────────────────────────────────────────────────────────────

def scrape_pciconcursos(session: requests.Session, regions: list[str]) -> list[dict]:
    """Scrape pciconcursos.com.br for LIBRAS interpreter roles."""
    results = []
    base = "https://www.pciconcursos.com.br"
    for kw in ["interprete de libras", "intérprete libras"]:
        url = f"{base}/concursos/?q={quote_plus(kw)}"
        soup = soup_get(session, url)
        if not soup:
            continue
        for card in soup.select("article.concurso, div.concurso-item, li.resultado"):
            title_el = card.find(["h2", "h3", "a"])
            title = title_el.get_text(strip=True) if title_el else ""
            link = ""
            if title_el and title_el.name == "a":
                link = urljoin(base, title_el.get("href", ""))
            elif card.find("a"):
                link = urljoin(base, card.find("a")["href"])
            date_el = card.select_one("time, span.data, div.data")
            date_str = date_el.get_text(strip=True) if date_el else ""
            text = card.get_text(" ", strip=True)
            pay_raw, pay_val = extract_payment(text)
            results.append({
                "title": title or "Concurso PCI",
                "url": link,
                "region": _detect_region(text, regions),
                "pub_date": date_str,
                "deadline": "",
                "excerpt": excerpt_snippet(text),
                "payment_raw": pay_raw,
                "payment_value_brl": pay_val,
                "type": "Concurso Público",
                "source": "pciconcursos.com.br",
                "above_threshold": is_above_threshold(pay_val, text),
                "scraped_at": datetime.now().isoformat(),
            })
    log.info("  pciconcursos: %d results", len(results))
    return results


def scrape_jcconcursos(session: requests.Session, regions: list[str]) -> list[dict]:
    """Scrape jcconcursos.com.br — uses Selenium if available (site blocks plain requests)."""
    results = []
    base = "https://www.jcconcursos.com.br"
    for region in regions[:2]:
        url = f"{base}/concursos/?q=interprete+libras&estado={quote_plus(region)}"
        # Try Selenium first; fall back to requests
        if SELENIUM_AVAILABLE:
            text_content = selenium_get_text(url, wait_selector="div.resultado, article, body")
            soup = BeautifulSoup(text_content, "html.parser") if text_content else None
        else:
            soup = soup_get(session, url)
        if not soup:
            continue
        for item in soup.select("div.resultado, div.concurso, article, li"):
            title_el = item.find(["h2", "h3", "a"])
            title = title_el.get_text(strip=True) if title_el else ""
            if not title or "libras" not in item.get_text("", strip=True).lower():
                continue
            link_el = item.find("a", href=True)
            link = urljoin(base, link_el["href"]) if link_el else ""
            text = item.get_text(" ", strip=True)
            pay_raw, pay_val = extract_payment(text)
            results.append({
                "title": title,
                "url": link,
                "region": region,
                "pub_date": "",
                "deadline": "",
                "excerpt": excerpt_snippet(text),
                "payment_raw": pay_raw,
                "payment_value_brl": pay_val,
                "type": "Concurso Público",
                "source": "jcconcursos.com.br",
                "above_threshold": is_above_threshold(pay_val, text),
                "scraped_at": datetime.now().isoformat(),
            })
    log.info("  jcconcursos: %d results", len(results))
    return results


# ─────────────────────────────────────────────────────────────────────────────
# DEDICATED SCRAPERS — PROCUREMENT / LICITAÇÕES
# ─────────────────────────────────────────────────────────────────────────────

def scrape_pncp(session: requests.Session, regions: list[str]) -> list[dict]:
    """
    Portal Nacional de Contratações Públicas — pncp.gov.br
    Uses the correct public search API (v2).
    """
    results = []
    # Correct PNCP public search endpoint (2025/2026)
    endpoints = [
        "https://pncp.gov.br/api/search/v1/contratos?q={kw}&size=20",
        "https://pncp.gov.br/api/search?q={kw}&tipos=edital&size=20",
    ]
    for kw in ["libras intérprete", "intérprete libras"]:
        for endpoint_tpl in endpoints:
            url = endpoint_tpl.format(kw=quote_plus(kw))
            resp = polite_get(session, url)
            if not resp:
                continue
            try:
                data = resp.json()
            except Exception:
                continue
            items = (
                data if isinstance(data, list)
                else data.get("data", data.get("itens", data.get("content", data.get("hits", []))))
            )
            if not items:
                continue
            for item in items:
                title = (
                    item.get("objetoContratacao")
                    or item.get("descricao")
                    or item.get("objeto", "")
                    or item.get("titulo", "")
                )
                if not title:
                    continue
                link = item.get("link", item.get("url", ""))
                num = item.get("numeroControlePNCP", "")
                if not link and num:
                    link = f"https://pncp.gov.br/app/editais/{num}"
                pub = item.get("dataPublicacaoEdital", item.get("dataPublicacao", ""))
                enc = item.get("dataEncerramentoPropostas", item.get("prazo", ""))
                value = item.get("valorTotal", item.get("valorEstimado", 0)) or 0
                text = str(title) + " " + str(item.get("descricaoObjeto", ""))
                region_raw = item.get("uf", item.get("estado", ""))
                results.append({
                    "title": str(title)[:200],
                    "url": link,
                    "region": REGION_MAP.get(str(region_raw).upper(), str(region_raw)) if region_raw else _detect_region(text, regions),
                    "pub_date": str(pub)[:20],
                    "deadline": str(enc)[:20],
                    "excerpt": excerpt_snippet(text),
                    "payment_raw": f"R$ {value:,.2f}" if value else "",
                    "payment_value_brl": float(value),
                    "type": "Licitação / Edital PNCP",
                    "source": "pncp.gov.br",
                    "above_threshold": float(value) >= CONFIG["MIN_EVENT_RATE"],
                    "scraped_at": datetime.now().isoformat(),
                })
            break  # if first endpoint worked, skip the second
    # Fallback: scrape PNCP search page directly
    if not results:
        url = "https://pncp.gov.br/app/editais?q=libras"
        if SELENIUM_AVAILABLE:
            text_content = selenium_get_text(url, wait_selector="body", timeout=20)
            if text_content and "libras" in text_content.lower():
                results.append({
                    "title": "Editais PNCP — ver página",
                    "url": url,
                    "region": regions[0] if regions else "Brasil",
                    "pub_date": "", "deadline": "",
                    "excerpt": excerpt_snippet(text_content[:2000]),
                    "payment_raw": "",
                    "payment_value_brl": 0.0,
                    "type": "Licitação / Edital PNCP",
                    "source": "pncp.gov.br",
                    "above_threshold": False,
                    "scraped_at": datetime.now().isoformat(),
                })
        else:
            log.info("  PNCP: install undetected-chromedriver to scrape JS page")
    log.info("  pncp.gov.br: %d results", len(results))
    return results


def scrape_licitaja(session: requests.Session, regions: list[str]) -> list[dict]:
    """Scrape licitaja.com.br search results."""
    results = []
    base = "https://www.licitaja.com.br"
    for region in regions:
        url = (
            f"{base}/licitacoes?search=interprete+libras"
            f"&estado={quote_plus(region)}"
        )
        soup = soup_get(session, url)
        if not soup:
            continue
        for row in soup.select("tr.licitacao, div.card-licitacao, li.item-licitacao"):
            cols = row.find_all(["td", "div", "span"])
            title = cols[0].get_text(strip=True) if cols else row.get_text(strip=True)[:100]
            link_el = row.find("a", href=True)
            link = urljoin(base, link_el["href"]) if link_el else ""
            text = row.get_text(" ", strip=True)
            pay_raw, pay_val = extract_payment(text)
            results.append({
                "title": title,
                "url": link,
                "region": region,
                "pub_date": "",
                "deadline": "",
                "excerpt": excerpt_snippet(text),
                "payment_raw": pay_raw,
                "payment_value_brl": pay_val,
                "type": "Licitação",
                "source": "licitaja.com.br",
                "above_threshold": is_above_threshold(pay_val, text),
                "scraped_at": datetime.now().isoformat(),
            })
    log.info("  licitaja: %d results", len(results))
    return results


def scrape_compras_gov(session: requests.Session) -> list[dict]:
    """Search compras.gov.br for LIBRAS contracts."""
    results = []
    url = (
        "https://www.compras.gov.br/transparencia/api/v1/licitacoes"
        "?descricaoItem=libras&itensPage=20"
    )
    resp = polite_get(session, url)
    if not resp:
        return results
    try:
        data = resp.json()
    except Exception:
        return results
    for item in data if isinstance(data, list) else data.get("licitacoes", []):
        title = item.get("descricaoObjeto", "Licitação compras.gov.br")
        value = item.get("valorTotal", 0) or 0
        results.append({
            "title": str(title)[:200],
            "url": "https://www.compras.gov.br",
            "region": item.get("uf", ""),
            "pub_date": item.get("dataPublicacao", ""),
            "deadline": item.get("dataAbertura", ""),
            "excerpt": str(title),
            "payment_raw": f"R$ {value:,.2f}" if value else "",
            "payment_value_brl": float(value),
            "type": "Compras.gov.br",
            "source": "compras.gov.br",
            "above_threshold": float(value) >= CONFIG["MIN_EVENT_RATE"],
            "scraped_at": datetime.now().isoformat(),
        })
    log.info("  compras.gov.br: %d results", len(results))
    return results


# ─────────────────────────────────────────────────────────────────────────────
# DEDICATED SCRAPERS — NGOs / EDITAIS
# ─────────────────────────────────────────────────────────────────────────────

def scrape_prosas(session: requests.Session, regions: list[str]) -> list[dict]:
    """
    Scrape prosas.com.br/editais for LIBRAS-related calls.
    Prosas lists NGO/foundation public calls.
    """
    results = []
    base = "https://prosas.com.br"
    for kw in ["libras", "interprete de libras"]:
        url = f"{base}/editais?search={quote_plus(kw)}"
        soup = soup_get(session, url)
        if not soup:
            continue
        for card in soup.select("div.edital-card, article.edital, div.card"):
            title_el = card.find(["h2", "h3", "h4", "a"])
            title = title_el.get_text(strip=True) if title_el else ""
            link_el = card.find("a", href=True)
            link = urljoin(base, link_el["href"]) if link_el else ""
            date_el = card.select_one("time, span.date, div.date")
            date_str = date_el.get_text(strip=True) if date_el else ""
            text = card.get_text(" ", strip=True)
            pay_raw, pay_val = extract_payment(text)
            detected = _detect_region(text, regions)
            results.append({
                "title": title,
                "url": link,
                "region": detected,
                "pub_date": date_str,
                "deadline": "",
                "excerpt": excerpt_snippet(text),
                "payment_raw": pay_raw,
                "payment_value_brl": pay_val,
                "type": "Edital ONG/Fundação",
                "source": "prosas.com.br",
                "above_threshold": is_above_threshold(pay_val, text),
                "scraped_at": datetime.now().isoformat(),
            })
    log.info("  prosas.com.br: %d results", len(results))
    return results


# ─────────────────────────────────────────────────────────────────────────────
# DEDICATED SCRAPERS — JOB BOARDS
# ─────────────────────────────────────────────────────────────────────────────

def scrape_indeed(session: requests.Session, regions: list[str]) -> list[dict]:
    """Scrape Indeed Brazil for LIBRAS interpreter jobs."""
    results = []
    base = "https://br.indeed.com"
    for region in regions:
        for kw in ["intérprete de libras", "interprete libras"]:
            url = (
                f"{base}/jobs?q={quote_plus(kw)}"
                f"&l={quote_plus(region)}&sort=date"
            )
            soup = soup_get(session, url)
            if not soup:
                continue
            for card in soup.select("div.job_seen_beacon, div.jobsearch-SerpJobCard, li.result"):
                title_el = card.find(["h2", "h3", "a", "span"], class_=re.compile(r"title|jobtitle", re.I))
                title = title_el.get_text(strip=True) if title_el else ""
                link_el = card.find("a", href=re.compile(r"/rc/clk|/pagead|/jobs"))
                link = urljoin(base, link_el["href"]) if link_el else ""
                sal_el = card.select_one("div.salary-snippet, span.salaryText, div[class*=salary]")
                salary_text = sal_el.get_text(strip=True) if sal_el else ""
                text = card.get_text(" ", strip=True)
                pay_raw, pay_val = extract_payment(salary_text or text)
                results.append({
                    "title": title,
                    "url": link,
                    "region": region,
                    "pub_date": "",
                    "deadline": "",
                    "excerpt": excerpt_snippet(text),
                    "payment_raw": pay_raw or salary_text,
                    "payment_value_brl": pay_val,
                    "type": "Vaga CLT/PJ",
                    "source": "indeed.com.br",
                    "above_threshold": is_above_threshold(pay_val, text),
                    "scraped_at": datetime.now().isoformat(),
                })
    log.info("  indeed.com.br: %d results", len(results))
    return results


def scrape_vagas_com(session: requests.Session, regions: list[str]) -> list[dict]:
    """Scrape vagas.com.br for LIBRAS interpreter jobs."""
    results = []
    base = "https://www.vagas.com.br"
    for region in regions:
        url = f"{base}/vagas-de-interprete-libras?do={quote_plus(region)}"
        soup = soup_get(session, url)
        if not soup:
            continue
        for card in soup.select("li.vaga, article.vaga, div.item-vaga"):
            title_el = card.find(["h2", "h3"])
            title = title_el.get_text(strip=True) if title_el else ""
            link_el = card.find("a", href=True)
            link = urljoin(base, link_el["href"]) if link_el else ""
            text = card.get_text(" ", strip=True)
            pay_raw, pay_val = extract_payment(text)
            results.append({
                "title": title,
                "url": link,
                "region": region,
                "pub_date": "",
                "deadline": "",
                "excerpt": excerpt_snippet(text),
                "payment_raw": pay_raw,
                "payment_value_brl": pay_val,
                "type": "Vaga CLT/PJ",
                "source": "vagas.com.br",
                "above_threshold": is_above_threshold(pay_val, text),
                "scraped_at": datetime.now().isoformat(),
            })
    log.info("  vagas.com.br: %d results", len(results))
    return results


def scrape_catho(session: requests.Session, regions: list[str]) -> list[dict]:
    """Scrape Catho for LIBRAS jobs via public search page."""
    results = []
    base = "https://www.catho.com.br"
    for region in regions:
        # Catho search URL format (2025/2026)
        url = f"{base}/vagas-emprego/?q=interprete+de+libras&where={quote_plus(region)}"
        if SELENIUM_AVAILABLE:
            text_content = selenium_get_text(url, wait_selector="article, div[class*=job], body")
            soup = BeautifulSoup(text_content, "html.parser") if text_content else None
        else:
            soup = soup_get(session, url)
        if not soup:
            continue
        for card in soup.select("article, li.vaga-item, div[class*=job-card], div[class*=JobCard]"):
            title_el = card.find(["h2", "h3"])
            title = title_el.get_text(strip=True) if title_el else ""
            if not title:
                continue
            link_el = card.find("a", href=True)
            link = urljoin(base, link_el["href"]) if link_el else ""
            text = card.get_text(" ", strip=True)
            pay_raw, pay_val = extract_payment(text)
            results.append({
                "title": title,
                "url": link,
                "region": region,
                "pub_date": "",
                "deadline": "",
                "excerpt": excerpt_snippet(text),
                "payment_raw": pay_raw,
                "payment_value_brl": pay_val,
                "type": "Vaga CLT/PJ",
                "source": "catho.com.br",
                "above_threshold": is_above_threshold(pay_val, text),
                "scraped_at": datetime.now().isoformat(),
            })
    log.info("  catho.com.br: %d results", len(results))
    return results


def scrape_99freelas(session: requests.Session, regions: list[str]) -> list[dict]:
    """Scrape 99freelas.com.br for LIBRAS freelance projects."""
    results = []
    base = "https://www.99freelas.com.br"
    url = f"{base}/projects?q=interprete+libras&skills=traducao"
    soup = soup_get(session, url)
    if not soup:
        return results
    for card in soup.select("li.project-item, div.project, article"):
        title_el = card.find(["h2", "h3"])
        title = title_el.get_text(strip=True) if title_el else ""
        link_el = card.find("a", href=True)
        link = urljoin(base, link_el["href"]) if link_el else ""
        text = card.get_text(" ", strip=True)
        pay_raw, pay_val = extract_payment(text)
        detected = _detect_region(text, regions)
        results.append({
            "title": title,
            "url": link,
            "region": detected or "Remoto",
            "pub_date": "",
            "deadline": "",
            "excerpt": excerpt_snippet(text),
            "payment_raw": pay_raw,
            "payment_value_brl": pay_val,
            "type": "Freelance",
            "source": "99freelas.com.br",
            "above_threshold": is_above_threshold(pay_val, text),
            "scraped_at": datetime.now().isoformat(),
        })
    log.info("  99freelas: %d results", len(results))
    return results


def scrape_workana(session: requests.Session) -> list[dict]:
    """Scrape Workana public listings for LIBRAS projects."""
    results = []
    base = "https://www.workana.com"
    url = f"{base}/jobs?service=translation&q=libras&language=pt"
    soup = soup_get(session, url)
    if not soup:
        return results
    for card in soup.select("article.project, div.project-item, li.project"):
        title_el = card.find(["h2", "h3"])
        title = title_el.get_text(strip=True) if title_el else ""
        link_el = card.find("a", href=True)
        link = urljoin(base, link_el["href"]) if link_el else ""
        text = card.get_text(" ", strip=True)
        pay_raw, pay_val = extract_payment(text)
        results.append({
            "title": title,
            "url": link,
            "region": "Remoto/Brasil",
            "pub_date": "",
            "deadline": "",
            "excerpt": excerpt_snippet(text),
            "payment_raw": pay_raw,
            "payment_value_brl": pay_val,
            "type": "Freelance",
            "source": "workana.com",
            "above_threshold": is_above_threshold(pay_val, text),
            "scraped_at": datetime.now().isoformat(),
        })
    log.info("  workana.com: %d results", len(results))
    return results


def scrape_getninjas(session: requests.Session, regions: list[str]) -> list[dict]:
    """Scrape GetNinjas for LIBRAS service requests."""
    results = []
    base = "https://www.getninjas.com.br"
    # GetNinjas uses slugified city names in the path
    state_slug_map = {
        "Rio Grande do Sul": "rio-grande-do-sul",
        "Santa Catarina": "santa-catarina",
        "Paraná": "parana",
        "São Paulo": "sao-paulo",
        "Rio de Janeiro": "rio-de-janeiro",
        "Minas Gerais": "minas-gerais",
        "Brasil": "",
    }
    for region in regions:
        slug = state_slug_map.get(region, region.lower().replace(" ", "-").replace("ã", "a").replace("é", "e").replace("ó", "o"))
        url = f"{base}/aulas/libras/{slug}" if slug else f"{base}/aulas/libras"
        soup = soup_get(session, url)
        if not soup:
            # Try the general search
            url = f"{base}/busca?q=interprete+libras&where={quote_plus(region)}"
            soup = soup_get(session, url)
        if not soup:
            continue
        for card in soup.select("div[class*=card], article, li[class*=request]"):
            title_el = card.find(["h2", "h3", "p"])
            title = title_el.get_text(strip=True) if title_el else "Serviço de Intérprete LIBRAS"
            if not title or len(title) < 5:
                continue
            text = card.get_text(" ", strip=True)
            pay_raw, pay_val = extract_payment(text)
            results.append({
                "title": title,
                "url": url,
                "region": region,
                "pub_date": "",
                "deadline": "",
                "excerpt": excerpt_snippet(text),
                "payment_raw": pay_raw,
                "payment_value_brl": pay_val,
                "type": "Freelance",
                "source": "getninjas.com.br",
                "above_threshold": is_above_threshold(pay_val, text),
                "scraped_at": datetime.now().isoformat(),
            })
    log.info("  getninjas: %d results", len(results))
    return results


# ─────────────────────────────────────────────────────────────────────────────
# DEDICATED SCRAPERS — CULTURAL NOTICES
# ─────────────────────────────────────────────────────────────────────────────

def scrape_cultura_gov(session: requests.Session, regions: list[str]) -> list[dict]:
    """
    Search for cultural LIBRAS notices.
    editais.cultura.gov.br is offline (2025) — searches cultura.gov.br and
    state secretariats directly instead.
    """
    results = []

    # Working alternatives for cultural notices
    urls_to_try = [
        ("https://www.cultura.gov.br/pesquisa?q=interprete+libras", "cultura.gov.br"),
        ("https://www.gov.br/cultura/pt-br/assuntos/editais?SearchableText=libras", "gov.br/cultura"),
    ]
    # Add state-specific secretariat searches
    state_secretariats = {
        "Rio Grande do Sul": "https://cultura.rs.gov.br/?s=libras",
        "Santa Catarina": "https://www.cultura.sc.gov.br/?s=libras",
        "Paraná": "https://www.cultura.pr.gov.br/?s=libras",
        "São Paulo": "https://www.cultura.sp.gov.br/?s=libras",
    }
    for region in regions:
        if region in state_secretariats:
            urls_to_try.append((state_secretariats[region], f"secretaria cultura {region}"))

    for url, source_name in urls_to_try:
        soup = soup_get(session, url)
        if not soup:
            continue
        for item in soup.select("article, div.edital, li.edital, div.resultado, div[class*=card]"):
            title_el = item.find(["h1", "h2", "h3"])
            title = title_el.get_text(strip=True) if title_el else ""
            if not title:
                continue
            text = item.get_text(" ", strip=True)
            # Only keep items mentioning libras
            if "libras" not in text.lower() and "libras" not in title.lower():
                continue
            link_el = item.find("a", href=True)
            link = link_el["href"] if link_el else url
            if link.startswith("/"):
                link = urljoin(url, link)
            date_el = item.select_one("time, span.date, span[class*=data]")
            date_str = date_el.get_text(strip=True) if date_el else ""
            pay_raw, pay_val = extract_payment(text)
            results.append({
                "title": title,
                "url": link,
                "region": _detect_region(text, regions) or regions[0],
                "pub_date": date_str,
                "deadline": "",
                "excerpt": excerpt_snippet(text),
                "payment_raw": pay_raw,
                "payment_value_brl": pay_val,
                "type": "Edital Cultural",
                "source": source_name,
                "above_threshold": is_above_threshold(pay_val, text),
                "scraped_at": datetime.now().isoformat(),
            })
    log.info("  cultura.gov.br: %d results", len(results))
    return results


def scrape_sympla(session: requests.Session, regions: list[str]) -> list[dict]:
    """Scrape Sympla for events seeking LIBRAS interpreters."""
    results = []
    base = "https://www.sympla.com.br"
    for region in regions:
        url = f"{base}/eventos?q=interprete+libras&state={quote_plus(region)}"
        soup = soup_get(session, url)
        if not soup:
            continue
        for card in soup.select("div.sympla-card, article.event-card, div[class*=card]"):
            title_el = card.find(["h2", "h3", "p"])
            title = title_el.get_text(strip=True) if title_el else ""
            link_el = card.find("a", href=True)
            link = urljoin(base, link_el["href"]) if link_el else ""
            text = card.get_text(" ", strip=True)
            pay_raw, pay_val = extract_payment(text)
            if title:
                results.append({
                    "title": title,
                    "url": link,
                    "region": region,
                    "pub_date": "",
                    "deadline": "",
                    "excerpt": excerpt_snippet(text),
                    "payment_raw": pay_raw,
                    "payment_value_brl": pay_val,
                    "type": "Evento Cultural",
                    "source": "sympla.com.br",
                    "above_threshold": is_above_threshold(pay_val, text),
                    "scraped_at": datetime.now().isoformat(),
                })
    log.info("  sympla: %d results", len(results))
    return results


# ─────────────────────────────────────────────────────────────────────────────
# GOOGLE-RESULT PAGE ENRICHMENT
# ─────────────────────────────────────────────────────────────────────────────

def enrich_google_result(
    item: dict,
    session: requests.Session,
    regions: list[str],
) -> dict:
    """
    Convert a raw Google search result dict into a standardised opportunity dict.
    Fetches the page if snippet lacks payment info.
    """
    text = item.get("snippet", "")
    pay_raw, pay_val = extract_payment(text)

    # If no payment found in snippet, try fetching the page
    if not pay_raw and item.get("url") and robots_allowed(item["url"]):
        resp = polite_get(session, item["url"])
        if resp:
            page_text = BeautifulSoup(resp.text, "html.parser").get_text(" ", strip=True)
            pay_raw, pay_val = extract_payment(page_text[:3000])
            text = page_text[:1500]

    url = item.get("url", "")
    opp_type = _classify_type(url, text)
    detected_region = _detect_region(text + " " + item.get("title", ""), regions)

    return {
        "title": item.get("title", "")[:250],
        "url": url,
        "region": detected_region,
        "pub_date": "",
        "deadline": "",
        "excerpt": excerpt_snippet(text),
        "payment_raw": pay_raw,
        "payment_value_brl": pay_val,
        "type": opp_type,
        "source": item.get("source", "Google"),
        "above_threshold": is_above_threshold(pay_val, text),
        "scraped_at": datetime.now().isoformat(),
    }


def _classify_type(url: str, text: str) -> str:
    """Heuristically classify the type of opportunity."""
    url_lower = url.lower()
    text_lower = text.lower()
    if any(k in url_lower for k in ["pncp", "licit", "compras.gov", "licitaja"]):
        return "Licitação / Pregão"
    if "concurso" in url_lower or "concurso" in text_lower:
        return "Concurso Público"
    if any(k in url_lower for k in ["cultura", "edital", "prosas", "fundobrasil"]):
        return "Edital ONG/Cultural"
    if any(k in url_lower for k in ["prefeitura", "municipio", ".gov.br"]):
        return "Câmara/Prefeitura"
    if any(k in url_lower for k in ["freelas", "workana", "getninjas"]):
        return "Freelance"
    if any(k in url_lower for k in ["catho", "indeed", "vagas.com", "infojobs", "empregos"]):
        return "Vaga CLT/PJ"
    if "evento" in text_lower or "sympla" in url_lower or "eventbrite" in url_lower:
        return "Evento"
    return "Outro"


def _detect_region(text: str, regions: list[str]) -> str:
    """Return the first region name found in text, or empty string."""
    text_upper = text.upper()
    for region in regions:
        if region.upper() in text_upper:
            return region
    # Also check UF codes
    for code, name in REGION_MAP.items():
        if len(code) == 2 and code in text_upper.split():
            return name
    return regions[0] if regions else ""


# ─────────────────────────────────────────────────────────────────────────────
# DEDUPLICATION
# ─────────────────────────────────────────────────────────────────────────────

def deduplicate(opportunities: list[dict]) -> list[dict]:
    """Remove duplicates by URL (normalised) and title similarity."""
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    unique = []
    for opp in opportunities:
        url = opp.get("url", "").rstrip("/").lower()
        # Normalise title to first 60 chars, lowercase
        title_key = re.sub(r"\s+", " ", opp.get("title", "").lower().strip())[:60]
        if url and url in seen_urls:
            continue
        if title_key and title_key in seen_titles:
            continue
        if url:
            seen_urls.add(url)
        if title_key:
            seen_titles.add(title_key)
        unique.append(opp)
    return unique


# ─────────────────────────────────────────────────────────────────────────────
# EXCEL EXPORT
# ─────────────────────────────────────────────────────────────────────────────

def save_excel(opportunities: list[dict], regions: list[str]) -> str:
    """Save opportunities to a formatted Excel file. Returns file path."""
    make_output_dir()
    region_slug = "_".join(r.replace(" ", "_") for r in regions[:3])
    date_slug = datetime.now().strftime("%Y%m%d_%H%M")
    filename = os.path.join(
        CONFIG["OUTPUT_DIR"],
        f"Oportunidades_LIBRAS_{region_slug}_{date_slug}.xlsx",
    )

    df = pd.DataFrame(opportunities, columns=OPPORTUNITY_COLUMNS)
    df.sort_values(["above_threshold", "payment_value_brl"], ascending=[False, False], inplace=True)
    df.drop_duplicates(subset=["url"], inplace=True)

    with pd.ExcelWriter(filename, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="Todas", index=False)

        # Sheet: only paid above threshold
        df_top = df[df["above_threshold"] == True]
        if not df_top.empty:
            df_top.to_excel(writer, sheet_name="Acima_do_Threshold", index=False)

        # Sheet: by type
        for opp_type, group in df.groupby("type"):
            sheet_name = re.sub(r"[^\w\s]", "", opp_type)[:31]
            group.to_excel(writer, sheet_name=sheet_name, index=False)

        # Auto-adjust column widths
        for sheet_name in writer.sheets:
            ws = writer.sheets[sheet_name]
            for col in ws.columns:
                max_len = max(
                    (len(str(cell.value)) for cell in col if cell.value), default=10
                )
                ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 60)

    log.info("Excel saved: %s (%d rows)", filename, len(df))
    return filename


# ─────────────────────────────────────────────────────────────────────────────
# HTML REPORT
# ─────────────────────────────────────────────────────────────────────────────

def save_html_report(opportunities: list[dict], regions: list[str]) -> str:
    """Generate a rich HTML report with filtering. Returns file path."""
    make_output_dir()
    region_slug = "_".join(r.replace(" ", "_") for r in regions[:3])
    date_slug = datetime.now().strftime("%Y%m%d_%H%M")
    filename = os.path.join(
        CONFIG["OUTPUT_DIR"],
        f"Relatorio_LIBRAS_{region_slug}_{date_slug}.html",
    )

    # Collect unique types for filter buttons
    types = sorted({o.get("type", "") for o in opportunities if o.get("type")})
    type_buttons = "\n".join(
        f'<button class="filter-btn" onclick="filterType(\'{t}\')">{t}</button>'
        for t in types
    )

    rows_html = ""
    for i, opp in enumerate(opportunities):
        pay_badge = ""
        if opp.get("above_threshold"):
            pay_badge = '<span class="badge-high">💰 Acima do threshold</span>'
        pay_display = opp.get("payment_raw", "") or "<em>não informado</em>"
        url = opp.get("url", "#")
        title = opp.get("title", "Sem título")
        link_html = f'<a href="{url}" target="_blank" rel="noopener">{title}</a>' if url != "#" else title
        rows_html += f"""
        <tr class="opp-row" data-type="{opp.get('type','')}" data-threshold="{str(opp.get('above_threshold',False)).lower()}">
          <td>{i+1}</td>
          <td>{link_html} {pay_badge}</td>
          <td><span class="type-tag">{opp.get('type','')}</span></td>
          <td>{opp.get('region','')}</td>
          <td>{pay_display}</td>
          <td>{opp.get('pub_date','')}</td>
          <td><small>{opp.get('excerpt','')[:200]}</small></td>
          <td><small>{opp.get('source','')}</small></td>
        </tr>"""

    total = len(opportunities)
    above = sum(1 for o in opportunities if o.get("above_threshold"))
    run_date = datetime.now().strftime("%d/%m/%Y %H:%M")
    region_display = ", ".join(regions)

    html = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Oportunidades LIBRAS — {region_display}</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: 'Segoe UI', Arial, sans-serif; background: #f5f7fa; color: #333; }}
  header {{ background: linear-gradient(135deg, #1a237e, #283593); color: white; padding: 2rem; }}
  header h1 {{ font-size: 1.8rem; margin-bottom: .5rem; }}
  header p {{ opacity: .85; font-size: .9rem; }}
  .stats {{ display: flex; gap: 1rem; padding: 1.5rem 2rem; flex-wrap: wrap; }}
  .stat-card {{ background: white; border-radius: 10px; padding: 1rem 1.5rem; box-shadow: 0 2px 8px rgba(0,0,0,.08); flex: 1; min-width: 150px; }}
  .stat-card .num {{ font-size: 2rem; font-weight: 700; color: #1a237e; }}
  .stat-card .lbl {{ font-size: .8rem; color: #777; text-transform: uppercase; letter-spacing: .05em; }}
  .filters {{ padding: 1rem 2rem; background: white; border-bottom: 1px solid #eee; display: flex; flex-wrap: wrap; gap: .5rem; align-items: center; }}
  .filters span {{ font-weight: 600; margin-right: .5rem; color: #555; font-size: .85rem; }}
  .filter-btn {{ background: #e8eaf6; color: #3949ab; border: none; border-radius: 20px; padding: .35rem .9rem; cursor: pointer; font-size: .8rem; transition: all .2s; }}
  .filter-btn:hover, .filter-btn.active {{ background: #3949ab; color: white; }}
  .filter-btn-all {{ background: #1a237e; color: white; }}
  .filter-paid {{ background: #e8f5e9; color: #2e7d32; }}
  .table-wrap {{ padding: 1rem 2rem; overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; background: white; border-radius: 10px; overflow: hidden; box-shadow: 0 2px 8px rgba(0,0,0,.06); }}
  th {{ background: #1a237e; color: white; padding: .75rem 1rem; text-align: left; font-size: .8rem; text-transform: uppercase; letter-spacing: .05em; }}
  td {{ padding: .7rem 1rem; border-bottom: 1px solid #f0f0f0; font-size: .88rem; vertical-align: top; }}
  tr:hover td {{ background: #f8f9ff; }}
  a {{ color: #3949ab; text-decoration: none; font-weight: 500; }}
  a:hover {{ text-decoration: underline; }}
  .type-tag {{ background: #e8eaf6; color: #3949ab; padding: .2rem .6rem; border-radius: 12px; font-size: .75rem; white-space: nowrap; }}
  .badge-high {{ background: #fff8e1; color: #f57f17; padding: .15rem .5rem; border-radius: 8px; font-size: .75rem; margin-left: .4rem; }}
  .hidden {{ display: none; }}
  footer {{ text-align: center; padding: 2rem; color: #999; font-size: .8rem; }}
  #search-box {{ border: 1px solid #ddd; border-radius: 20px; padding: .4rem 1rem; font-size: .85rem; min-width: 220px; }}
</style>
</head>
<body>
<header>
  <h1>🤟 Oportunidades para Intérpretes de LIBRAS</h1>
  <p>Região: <strong>{region_display}</strong> &nbsp;|&nbsp; Gerado em: {run_date}</p>
</header>
<div class="stats">
  <div class="stat-card"><div class="num">{total}</div><div class="lbl">Total de oportunidades</div></div>
  <div class="stat-card"><div class="num" style="color:#2e7d32">{above}</div><div class="lbl">Acima do threshold</div></div>
  <div class="stat-card"><div class="num">{len(types)}</div><div class="lbl">Tipos encontrados</div></div>
  <div class="stat-card"><div class="num">{len(set(o.get('source','') for o in opportunities))}</div><div class="lbl">Fontes consultadas</div></div>
</div>
<div class="filters">
  <span>Filtrar por tipo:</span>
  <button class="filter-btn filter-btn-all active" onclick="filterType('all')">Todos</button>
  <button class="filter-btn filter-paid" onclick="filterPaid()">💰 Só pagos</button>
  {type_buttons}
  &nbsp;&nbsp;
  <input type="text" id="search-box" placeholder="Buscar por palavra-chave..." oninput="filterSearch(this.value)">
</div>
<div class="table-wrap">
<table id="main-table">
<thead>
  <tr>
    <th>#</th><th>Título</th><th>Tipo</th><th>Região</th>
    <th>Pagamento</th><th>Data</th><th>Trecho</th><th>Fonte</th>
  </tr>
</thead>
<tbody>
{rows_html}
</tbody>
</table>
</div>
<footer>Gerado por Libras_Opportunities_Scraper.py — uso ético e responsável</footer>
<script>
let activeType = 'all';
let paidOnly = false;
let searchTerm = '';
function applyFilters() {{
  const rows = document.querySelectorAll('.opp-row');
  rows.forEach(row => {{
    let show = true;
    if (activeType !== 'all' && row.dataset.type !== activeType) show = false;
    if (paidOnly && row.dataset.threshold !== 'true') show = false;
    if (searchTerm) {{
      const text = row.textContent.toLowerCase();
      if (!text.includes(searchTerm)) show = false;
    }}
    row.classList.toggle('hidden', !show);
  }});
}}
function filterType(t) {{
  activeType = t; paidOnly = false;
  document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
  event.target.classList.add('active');
  applyFilters();
}}
function filterPaid() {{
  paidOnly = !paidOnly; activeType = 'all';
  document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
  event.target.classList.toggle('active', paidOnly);
  applyFilters();
}}
function filterSearch(val) {{
  searchTerm = val.toLowerCase();
  applyFilters();
}}
</script>
</body>
</html>"""

    with open(filename, "w", encoding="utf-8") as f:
        f.write(html)
    log.info("HTML report saved: %s", filename)
    return filename


# ─────────────────────────────────────────────────────────────────────────────
# EMAIL DELIVERY
# ─────────────────────────────────────────────────────────────────────────────

def send_email(
    to_address: str,
    excel_path: str,
    html_path: str,
    opportunities: list[dict],
    regions: list[str],
):
    """Send the Excel + HTML report by email via Gmail SMTP (TLS)."""
    if not CONFIG["EMAIL_FROM"] or not CONFIG["EMAIL_PASSWORD"]:
        log.warning("Email not configured. Set EMAIL_FROM and EMAIL_PASSWORD env vars.")
        return

    region_display = ", ".join(regions)
    above = sum(1 for o in opportunities if o.get("above_threshold"))
    subject = (
        f"🤟 {len(opportunities)} oportunidades LIBRAS — "
        f"{region_display} — {datetime.now().strftime('%d/%m/%Y')}"
    )

    msg = MIMEMultipart("mixed")
    msg["From"] = CONFIG["EMAIL_FROM"]
    msg["To"] = to_address
    msg["Subject"] = subject

    body = (
        f"<h2>Oportunidades para Intérpretes de LIBRAS</h2>"
        f"<p>Região: <strong>{region_display}</strong></p>"
        f"<p>Total encontrado: <strong>{len(opportunities)}</strong></p>"
        f"<p>Acima do threshold de pagamento: <strong>{above}</strong></p>"
        f"<p>Veja o relatório HTML anexo para visualização completa com filtros.</p>"
    )
    msg.attach(MIMEText(body, "html"))

    for path in [excel_path, html_path]:
        if path and os.path.exists(path):
            with open(path, "rb") as f:
                part = MIMEBase("application", "octet-stream")
                part.set_payload(f.read())
                encoders.encode_base64(part)
                part.add_header(
                    "Content-Disposition",
                    f"attachment; filename={os.path.basename(path)}",
                )
                msg.attach(part)

    try:
        with smtplib.SMTP(CONFIG["SMTP_SERVER"], CONFIG["SMTP_PORT"]) as server:
            server.ehlo()
            server.starttls()
            server.login(CONFIG["EMAIL_FROM"], CONFIG["EMAIL_PASSWORD"])
            server.sendmail(CONFIG["EMAIL_FROM"], to_address, msg.as_string())
        log.info("Email sent to %s", to_address)
    except Exception as exc:
        log.error("Email sending failed: %s", exc)


# ─────────────────────────────────────────────────────────────────────────────
# MAIN ORCHESTRATOR
# ─────────────────────────────────────────────────────────────────────────────

def run_scraper(regions: list[str], days: int = 30, email_to: str = "") -> list[dict]:
    """
    Main entry point. Runs all scrapers and returns combined list.
    """
    log.info("=" * 60)
    log.info("LIBRAS Opportunities Scraper — Start")
    log.info("Regions: %s  |  Lookback: %d days", regions, days)
    log.info("=" * 60)

    session = get_session()
    all_opps: list[dict] = []

    # ── 1. PUBLIC TENDERS / CONCURSOS ─────────────────────────────────────────
    log.info("[1/7] Scraping public tender sites...")
    all_opps += scrape_pciconcursos(session, regions)
    all_opps += scrape_jcconcursos(session, regions)

    # ── 2. PROCUREMENT PORTALS ────────────────────────────────────────────────
    log.info("[2/7] Scraping procurement portals...")
    all_opps += scrape_pncp(session, regions)
    all_opps += scrape_licitaja(session, regions)
    all_opps += scrape_compras_gov(session)

    # ── 3. JOB BOARDS ─────────────────────────────────────────────────────────
    log.info("[3/7] Scraping job boards...")
    all_opps += scrape_indeed(session, regions)
    all_opps += scrape_vagas_com(session, regions)
    all_opps += scrape_catho(session, regions)

    # ── 4. FREELANCE PLATFORMS ────────────────────────────────────────────────
    log.info("[4/7] Scraping freelance platforms...")
    all_opps += scrape_99freelas(session, regions)
    all_opps += scrape_workana(session)
    all_opps += scrape_getninjas(session, regions)

    # ── 5. CULTURAL NOTICES ───────────────────────────────────────────────────
    log.info("[5/7] Scraping cultural notices...")
    all_opps += scrape_cultura_gov(session, regions)
    all_opps += scrape_sympla(session, regions)

    # ── 6. NGO / FOUNDATIONS ─────────────────────────────────────────────────
    log.info("[6/7] Scraping NGO/foundation calls...")
    all_opps += scrape_prosas(session, regions)

    # ── 7. GOOGLE SEARCH (broadest net) ───────────────────────────────────────
    log.info("[7/7] Running Google searches...")
    google_queries = build_google_queries(regions)
    raw_google = advanced_google_search(google_queries, session, max_results_per_query=8)
    log.info("  Google raw results: %d — enriching...", len(raw_google))
    for item in raw_google:
        if item.get("url"):
            enriched = enrich_google_result(item, session, regions)
            all_opps.append(enriched)

    # ── DEDUP + SORT ──────────────────────────────────────────────────────────
    all_opps = deduplicate(all_opps)
    all_opps.sort(key=lambda x: (
        not x.get("above_threshold", False),
        -x.get("payment_value_brl", 0),
    ))

    log.info("Total unique opportunities: %d", len(all_opps))

    # ── EXPORT ────────────────────────────────────────────────────────────────
    excel_path = save_excel(all_opps, regions)
    html_path = save_html_report(all_opps, regions)

    # ── EMAIL ─────────────────────────────────────────────────────────────────
    if email_to:
        send_email(email_to, excel_path, html_path, all_opps, regions)

    log.info("Done! Files saved in '%s/'", CONFIG["OUTPUT_DIR"])
    log.info("  Excel : %s", excel_path)
    log.info("  HTML  : %s", html_path)
    return all_opps


# ─────────────────────────────────────────────────────────────────────────────
# SCHEDULER (daily mode)
# ─────────────────────────────────────────────────────────────────────────────

def schedule_daily(regions: list[str], days: int, email_to: str, run_time: str = "07:00"):
    """Schedule the scraper to run daily at a fixed time."""
    log.info("Daily mode: will run every day at %s", run_time)
    run_scraper(regions, days, email_to)  # run immediately once

    schedule.every().day.at(run_time).do(
        run_scraper, regions=regions, days=days, email_to=email_to
    )
    while True:
        schedule.run_pending()
        time.sleep(60)


# ─────────────────────────────────────────────────────────────────────────────
# CLI ENTRY POINT
# ─────────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Find paid LIBRAS interpreter opportunities across Brazil.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python Libras_Opportunities_Scraper.py --region RS --days 30
  python Libras_Opportunities_Scraper.py --region "RS,SC,PR" --days 15
  python Libras_Opportunities_Scraper.py --region Brasil --days 7 --email you@gmail.com
  python Libras_Opportunities_Scraper.py --region RS --daily
        """,
    )
    parser.add_argument(
        "--region", "-r",
        default="",
        help='State abbreviation(s) or city/region name. Separate multiple with comma. E.g. "RS" or "RS,SC,PR" or "Porto Alegre"',
    )
    parser.add_argument(
        "--days", "-d",
        type=int,
        default=30,
        help="Lookback window in days (default: 30)",
    )
    parser.add_argument(
        "--email", "-e",
        default="",
        help="Send report to this email address (requires EMAIL_FROM + EMAIL_PASSWORD env vars)",
    )
    parser.add_argument(
        "--daily",
        action="store_true",
        help="Enable daily scheduling mode (runs at 07:00 every day)",
    )
    parser.add_argument(
        "--time",
        default="07:00",
        help="Time for daily run (HH:MM, default: 07:00)",
    )
    parser.add_argument(
        "--min-rate",
        type=float,
        default=80.0,
        help="Minimum R$/hour to flag as above threshold (default: 80)",
    )
    parser.add_argument(
        "--min-event",
        type=float,
        default=500.0,
        help="Minimum R$/event to flag as above threshold (default: 500)",
    )

    args = parser.parse_args()

    # Update thresholds from CLI
    CONFIG["MIN_HOURLY_RATE"] = args.min_rate
    CONFIG["MIN_EVENT_RATE"] = args.min_event

    # Interactive prompt if region not supplied
    raw_region = args.region
    if not raw_region:
        raw_region = input(
            "Enter region(s) (e.g. RS or RS,SC,PR or 'Brasil'): "
        ).strip()
    if not raw_region:
        raw_region = "Brasil"

    regions = normalise_region(raw_region)
    log.info("Normalised regions: %s", regions)

    if args.daily:
        schedule_daily(regions, args.days, args.email, args.time)
    else:
        run_scraper(regions, args.days, args.email)


if __name__ == "__main__":
    main()
