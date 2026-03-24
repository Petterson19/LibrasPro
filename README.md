# 🤟 Libras Opportunities Scraper

Finds **paid opportunities for LIBRAS interpreters** across Brazil — automatically and ethically.

Covers public tenders, city-hall procurement, freelance platforms, job boards, NGO calls, cultural notices, and Google searches with advanced operators.

---

## ✅ What it finds

| Category | Sources |
|---|---|
| Concursos Públicos | pciconcursos.com.br, jcconcursos.com.br |
| Licitações / Pregões | pncp.gov.br, licitaja.com.br, compras.gov.br |
| Vagas CLT/PJ | indeed.com.br, vagas.com.br, catho.com.br |
| Freelance | 99freelas.com.br, workana.com, getninjas.com.br |
| Editais Culturais | editais.cultura.gov.br, sympla.com.br |
| Editais ONG/Fundação | prosas.com.br |
| Busca ampliada | Google (operadores avançados + site:.gov.br) |

---

## 🚀 Quick start

### 1. Install Python dependencies

```bash
pip install -r requirements.txt
```

> Requires **Python 3.11+** and **Google Chrome** installed (for Selenium).
> If Chrome is not available, JS-heavy pages are skipped gracefully.

### 2. Run

```bash
# Search for opportunities in Rio Grande do Sul, last 30 days
python Libras_Opportunities_Scraper.py --region RS --days 30

# Multiple states
python Libras_Opportunities_Scraper.py --region "RS,SC,PR" --days 15

# City name
python Libras_Opportunities_Scraper.py --region "Porto Alegre" --days 30

# Whole country
python Libras_Opportunities_Scraper.py --region Brasil --days 7

# With email delivery
python Libras_Opportunities_Scraper.py --region RS --email você@gmail.com

# Daily mode (runs at 07:00 every day)
python Libras_Opportunities_Scraper.py --region RS --daily --time 08:00
```

---

## 📂 Output

Results are saved in the `output/` folder:

| File | Description |
|---|---|
| `Oportunidades_LIBRAS_RS_20260323_0730.xlsx` | Excel with multiple sheets: all results, above-threshold, by type |
| `Relatorio_LIBRAS_RS_20260323_0730.html` | **Interactive HTML report** — open in any browser, filter by type/payment |

---

## ⚙️ Configuration

### Environment variables (optional but recommended)

```bash
# Email delivery (Gmail)
export EMAIL_FROM="seu@gmail.com"
export EMAIL_PASSWORD="sua_senha_de_app"   # use Gmail App Password, not your main password

# SerpAPI (optional — more reliable Google results)
export SERPAPI_KEY="your_key_here"
```

### Gmail App Password
If you use Gmail, create an **App Password** instead of your regular password:
1. Go to your Google Account → Security → 2-Step Verification
2. Scroll to "App passwords" → Generate one for "Mail"
3. Use that 16-character code as `EMAIL_PASSWORD`

### Payment thresholds
Default: flag opportunities paying **≥ R$ 80/hour** or **≥ R$ 500/event**.

```bash
python Libras_Opportunities_Scraper.py --region RS --min-rate 100 --min-event 800
```

---

## 🔑 SerpAPI (optional but recommended for Google results)

Without SerpAPI, Google searches fall back to scraping the HTML results page, which Google may block with CAPTCHAs.

SerpAPI's free tier gives ~100 searches/month — usually enough for daily runs on 1–2 regions.

1. Sign up at https://serpapi.com
2. Copy your API key
3. `export SERPAPI_KEY="your_key_here"`

---

## ⏱️ GitHub Actions (automated daily runs)

Create `.github/workflows/libras_scraper.yml`:

```yaml
name: LIBRAS Daily Scraper

on:
  schedule:
    - cron: '0 10 * * *'    # daily at 10:00 UTC (07:00 BRT)
  workflow_dispatch:         # also allow manual trigger

jobs:
  scrape:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.12'
      - name: Install Chrome
        run: |
          sudo apt-get update
          sudo apt-get install -y google-chrome-stable
      - name: Install dependencies
        run: pip install -r requirements.txt
      - name: Run scraper
        env:
          EMAIL_FROM: ${{ secrets.EMAIL_FROM }}
          EMAIL_PASSWORD: ${{ secrets.EMAIL_PASSWORD }}
          SERPAPI_KEY: ${{ secrets.SERPAPI_KEY }}
        run: |
          python Libras_Opportunities_Scraper.py \
            --region "RS,SC,PR" \
            --days 2 \
            --email ${{ secrets.EMAIL_FROM }}
      - name: Upload results
        uses: actions/upload-artifact@v4
        with:
          name: libras-results
          path: output/
```

Add your secrets in GitHub repo Settings → Secrets.

---

## 🤖 Ethical scraping principles

The script:
- Uses a realistic User-Agent string
- Waits 2–5 seconds between requests (random delay)
- Checks `robots.txt` before fetching any page
- Never floods any single site
- Only reads publicly accessible pages

---

## 🛠️ Extending the scraper

Each source is a separate function (`scrape_pncp`, `scrape_catho`, etc.). To add a new source:

```python
def scrape_mynewsite(session, regions):
    results = []
    url = "https://mynewsite.com/search?q=libras"
    soup = soup_get(session, url)
    for card in soup.select("div.job-card"):
        text = card.get_text(" ", strip=True)
        pay_raw, pay_val = extract_payment(text)
        results.append({
            "title": ...,
            "url": ...,
            "region": ...,
            "pub_date": "",
            "deadline": "",
            "excerpt": excerpt_snippet(text),
            "payment_raw": pay_raw,
            "payment_value_brl": pay_val,
            "type": "Vaga CLT/PJ",
            "source": "mynewsite.com",
            "above_threshold": is_above_threshold(pay_val, text),
            "scraped_at": datetime.now().isoformat(),
        })
    return results
```

Then add `all_opps += scrape_mynewsite(session, regions)` inside `run_scraper()`.

---

## 📋 LIBRAS keyword variants searched

- "intérprete de libras"
- "intérprete libras"
- "intérprete de LIBRAS"
- "intérprete de língua de sinais"
- "tradutor libras"
- "intérprete em libras"
- "LIBRAS intérprete"
- "tradutor/intérprete de Libras"

---

## 📄 License

MIT — free to use and modify. Attribution appreciated.
