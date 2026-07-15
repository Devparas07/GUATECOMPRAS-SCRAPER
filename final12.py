#!/usr/bin/env python3
"""
GuateCompras Scraper - FINAL VERSION WITH DOCUMENT DOWNLOADS
- Uses Playwright browser download (not requests) to bypass 403
- Clicks Procurement Documents tab + expands accordions
- Downloads every document via browser session
- Extracts tender data (footer cleaned)
- Extracts Tipos de Producto (product type) table
- Extracts Action History + saves screenshot
- Returns JSON with paths + tender data + product types + action history
"""

import asyncio
import json
import re
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from flask import Flask, request, jsonify, send_file
import requests as req_lib
from camoufox import AsyncCamoufox
from anticaptchaofficial.turnstileproxyless import turnstileProxyless

# ===================== CONFIG =====================
ANTICAPTCHA_API_KEY = os.environ.get("ANTICAPTCHA_API_KEY", "")
PORT = int(os.environ.get("PORT", "5000"))
DOWNLOAD_DIR = os.environ.get("DOWNLOAD_DIR", "/root/scraper/downloaded_docs")
# ==================================================

if not ANTICAPTCHA_API_KEY:
    raise RuntimeError("ANTICAPTCHA_API_KEY is not set. Add it to your .env file.")

os.makedirs(DOWNLOAD_DIR, exist_ok=True)
app = Flask(__name__)

# Serializes scrapes: only one browser/captcha-solve runs at a time.
import threading
scrape_lock = threading.Lock()


class AntiCaptchaSolver:
    def __init__(self, api_key):
        self.api_key = api_key

    def solve_turnstile(self, sitekey, page_url):
        print(f"Solving Turnstile...")
        solver = turnstileProxyless()
        solver.set_verbose(1)
        solver.set_key(self.api_key)
        solver.set_website_url(page_url)
        solver.set_website_key(sitekey)
        solver.set_action("managed")
        token = solver.solve_and_return_solution()
        if token != 0:
            print(f"Token solved!")
            return token
        else:
            raise Exception(f"AntiCaptcha error: {solver.error_code}")


class GuateComprasScraper:
    def __init__(self):
        self.browser = None
        self.page = None
        self.captcha_solver = AntiCaptchaSolver(ANTICAPTCHA_API_KEY)

    async def __aenter__(self):
        self.browser = await AsyncCamoufox(
            headless=True,
            humanize=True,
            block_images=False,
            geoip=False,
            locale="es-GT",
            main_world_eval=True,
        ).__aenter__()
        self.page = await self.browser.new_page()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.browser:
            await self.browser.__aexit__(exc_type, exc_val, exc_tb)

    async def solve_captcha(self, nog_id):
        try:
            current_url = self.page.url
            from urllib.parse import urlparse, parse_qs
            parsed = urlparse(current_url)
            tk = parse_qs(parsed.query).get('tk', [None])[0]

            # Poll for the sitekey for up to 20s (was a fixed 5s wait —
            # slow page loads made the solve fail instantly)
            sitekey = None
            for _ in range(10):
                await self.page.wait_for_timeout(2000)
                sitekey = await self.page.evaluate("""
                    () => {
                        const el = document.querySelector('[data-sitekey]');
                        if (el) return el.getAttribute('data-sitekey');
                        return null;
                    }
                """)
                if sitekey:
                    break
            if not sitekey:
                print("  No sitekey found on page")
                return False

            token = self.captcha_solver.solve_turnstile(sitekey, current_url)
            cookies = await self.page.context.cookies()
            cookie_dict = {c['name']: c['value'] for c in cookies}

            ajax_url = "https://www.guatecompras.gt/sistema/PageCaptcha.aspx/ValidarCaptcha"
            headers = {
                "Content-Type": "application/json; charset=utf-8",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": current_url,
                "Origin": "https://www.guatecompras.gt",
            }
            payload = json.dumps({"token": token, "urlRedirect": tk})
            response = req_lib.post(ajax_url, data=payload, headers=headers, cookies=cookie_dict, timeout=30)

            redirect_url = None
            try:
                resp_json = response.json()
                if 'd' in resp_json:
                    inner = json.loads(resp_json['d'])
                    resultado = inner.get('resultado', {}).get('resultado', {})
                    if resultado.get('exito', '').lower() == 'true':
                        redirect_url = resultado.get('redirect')
            except:
                pass

            if redirect_url:
                full_url = "https://www.guatecompras.gt" + redirect_url
                await self.page.goto(full_url, timeout=30000)
            else:
                nog_url = f"https://www.guatecompras.gt/concursos/consultaConcurso.aspx?nog={nog_id}&o=5"
                await self.page.goto(nog_url, timeout=30000)

            await self.page.wait_for_load_state('domcontentloaded')
            await self.page.wait_for_timeout(3000)
            return True

        except Exception as e:
            print(f"Captcha error: {e}")
            return False

    def clean_filename(self, filename):
        filename = re.sub(r'\s*\(\d+\s+Downloads?\)', '', filename, flags=re.IGNORECASE)
        filename = re.sub(r'\s*\(\d+\s+Descargas?\)', '', filename, flags=re.IGNORECASE)
        return filename.strip()

    async def download_via_browser(self, url, filename, nog_id):
        """Use the browser itself to download — bypasses 403"""
        try:
            nog_folder = os.path.join(DOWNLOAD_DIR, str(nog_id))
            os.makedirs(nog_folder, exist_ok=True)

            if url.startswith('/'):
                full_url = "https://www.guatecompras.gt" + url
            else:
                full_url = url

            filename = self.clean_filename(filename)
            file_path = os.path.join(nog_folder, filename)

            print(f"  Browser downloading: {filename}")
            print(f"  URL: {full_url}")

            async with self.page.expect_download(timeout=60000) as download_info:
                await self.page.evaluate(f"""
                    () => {{
                        const a = document.createElement('a');
                        a.href = '{full_url}';
                        a.download = '';
                        document.body.appendChild(a);
                        a.click();
                        document.body.removeChild(a);
                    }}
                """)

            download = await download_info.value
            await download.save_as(file_path)

            size = os.path.getsize(file_path)
            size_kb = round(size / 1024, 1)
            print(f"  Saved: {file_path} ({size_kb} KB)")

            return {
                "filename": filename,
                "path": file_path,
                "size_kb": size_kb,
                "url": full_url,
                "success": True
            }

        except Exception as e:
            print(f"  Browser download FAILED for {filename}: {e}")
            return {
                "filename": filename,
                "url": url,
                "error": str(e),
                "success": False
            }

    async def open_procurement_tab(self):
        """Click the Procurement Documents tab"""
        print("Clicking Procurement Documents tab...")
        clicked = await self.page.evaluate("""
            () => {
                const keywords = ['procurement doc', 'documentos del proceso', 'anexo'];
                const allLinks = document.querySelectorAll('a, li > a, .nav-tabs a');
                for (const a of allLinks) {
                    const txt = a.innerText.toLowerCase().trim();
                    if (keywords.some(k => txt.includes(k))) {
                        a.click();
                        return 'clicked: ' + a.innerText.trim();
                    }
                }
                return 'tab not found';
            }
        """)
        print(f"  Tab result: {clicked}")
        await self.page.wait_for_timeout(2000)

    async def expand_accordions_and_get_links(self):
        """Click every accordion header to expand, then collect all doc links"""
        print("Expanding accordion sections...")

        clicked = await self.page.evaluate("""
            () => {
                const headers = document.querySelectorAll(
                    '.accordionCabecera, [class*="accordionCab"], [id*="CabeceraTiposAnexo"]'
                );
                let count = 0;
                headers.forEach(h => { try { h.click(); count++; } catch(e) {} });
                return count;
            }
        """)
        print(f"  Clicked {clicked} accordion headers")
        await self.page.wait_for_timeout(2000)

        documents = await self.page.evaluate("""
            () => {
                const docs = [];
                const seen = new Set();
                document.querySelectorAll('a[href*="/concursos/files/"]').forEach(link => {
                    const href = link.getAttribute('href');
                    const text = (link.innerText || link.textContent || '').trim();
                    if (href && !seen.has(href)) {
                        seen.add(href);
                        docs.push({ filename: text || href.split('/').pop(), url: href });
                    }
                });
                return docs;
            }
        """)

        print(f"  Found {len(documents)} document links:")
        for d in documents:
            print(f"    - {d['filename']}  →  {d['url']}")

        return documents

    async def extract_product_types(self):
        """Click 'Tipos de Producto' tab, expand its accordion sections,
        and extract the product specification table(s)
        (Nombre / Cantidad / Unidad de Medida rows)."""
        print("\nClicking Tipos de Producto tab...")
        clicked = await self.page.evaluate("""
            () => {
                const keywords = ['tipos de producto', 'product types'];
                const allLinks = document.querySelectorAll('a, li > a, .nav-tabs a');
                for (const a of allLinks) {
                    const txt = a.innerText.toLowerCase().trim();
                    if (keywords.some(k => txt.includes(k))) {
                        a.click();
                        return 'clicked: ' + a.innerText.trim();
                    }
                }
                return 'tab not found';
            }
        """)
        print(f"  Tab result: {clicked}")
        await self.page.wait_for_timeout(2000)

        # Expand any accordion sections within this tab (e.g. "(51121710) Losartan potásico")
        expanded = await self.page.evaluate("""
            () => {
                const headers = document.querySelectorAll(
                    '.accordionCabecera, [class*="accordionCab"], [class*="panel-heading"]'
                );
                let count = 0;
                headers.forEach(h => { try { h.click(); count++; } catch(e) {} });
                return count;
            }
        """)
        print(f"  Expanded {expanded} product-type sections")
        await self.page.wait_for_timeout(2000)

        product_types = await self.page.evaluate("""
            () => {
                const results = [];
                document.querySelectorAll('table').forEach(table => {
                    const headerRow = table.querySelector('tr');
                    if (!headerRow) return;
                    const headers = Array.from(headerRow.querySelectorAll('th, td'))
                        .map(c => c.innerText.trim().toLowerCase());
                    if (headers.some(h => h.includes('nombre')) &&
                        headers.some(h => h.includes('cantidad'))) {
                        const rows = table.querySelectorAll('tr');
                        rows.forEach((row, idx) => {
                            if (idx === 0) return; // skip header
                            const cells = row.querySelectorAll('td');
                            if (cells.length >= 3) {
                                results.push({
                                    nombre: cells[0].innerText.trim(),
                                    cantidad: cells[1].innerText.trim(),
                                    unidad_medida: cells[2].innerText.trim()
                                });
                            }
                        });
                    }
                });
                return results;
            }
        """)

        print(f"  Found {len(product_types)} product type rows")
        for p in product_types:
            print(f"    - {p['nombre']} | {p['cantidad']} | {p['unidad_medida']}")

        return product_types

    async def scrape_nog(self, nog_id):
        print(f"\n========== NOG: {nog_id} ==========")

        # 1. Homepage
        await self.page.goto("https://www.guatecompras.gt/", timeout=60000)
        await self.page.wait_for_load_state('domcontentloaded')
        await self.page.wait_for_timeout(3000)

        # 2. Enter NOG
        search_selector = 'input[name="ctl00$ContentBlockHolder$txtInputNOG"]'
        try:
            await self.page.wait_for_selector(search_selector, timeout=15000)
            await self.page.fill(search_selector, nog_id)
        except Exception as e:
            return {"nog_id": nog_id, "status": "error", "error": f"Search box: {e}"}

        await self.page.wait_for_timeout(1000)

        # 3. Search
        try:
            await self.page.locator('#ctl00_ContentBlockHolder_imgBtnNOG').click()
        except:
            await self.page.keyboard.press('Enter')

        await self.page.wait_for_load_state('domcontentloaded')
        await self.page.wait_for_timeout(3000)

        # 4. Captcha — retry up to 3 times, and VERIFY it actually cleared
        for attempt in range(1, 4):
            if 'PageCaptcha' not in self.page.url and 'captcha' not in self.page.url.lower():
                break  # no captcha (or already cleared)
            print(f"Captcha detected, solving... (attempt {attempt}/3)")
            solved = await self.solve_captcha(nog_id)
            await self.page.wait_for_timeout(3000)
            if solved and 'captcha' not in self.page.url.lower():
                print("  Captcha cleared.")
                break
            if attempt < 3:
                # Reload the captcha page to get a fresh challenge before retrying
                print("  Solve failed — reloading for a fresh challenge...")
                try:
                    await self.page.reload(timeout=30000)
                    await self.page.wait_for_load_state('domcontentloaded')
                except Exception:
                    pass
        else:
            return {"nog_id": nog_id, "status": "error",
                    "error": "Captcha could not be solved after 3 attempts"}

        # Belt-and-braces: if we somehow still sit on a captcha page, fail loudly
        # instead of silently scraping the captcha page as if it were data.
        if 'captcha' in self.page.url.lower():
            return {"nog_id": nog_id, "status": "error",
                    "error": "Still on captcha page after solve attempts"}

        await self.page.wait_for_timeout(3000)

        # 5. Click result row if on results list
        try:
            await self.page.wait_for_selector("tr.TablaFilaMix1, tr.TablaFilaMix2", timeout=8000)
            rows = await self.page.locator("tr.TablaFilaMix1, tr.TablaFilaMix2").all()
            for row in rows:
                nog_link = row.locator("a")
                if await nog_link.count() > 0:
                    found_nog = (await nog_link.first.text_content()).strip()
                    if nog_id in found_nog:
                        await nog_link.first.click()
                        await self.page.wait_for_load_state('domcontentloaded')
                        await self.page.wait_for_timeout(3000)
                        break
        except:
            pass

        print(f"Detail URL: {self.page.url}")

        # 6. Click Procurement Documents tab
        await self.open_procurement_tab()

        # 7. Expand accordions + get links
        documents = await self.expand_accordions_and_get_links()

        # 8. Download each file via browser (bypasses 403)
        print(f"\nDownloading {len(documents)} documents via browser...")
        downloaded = []
        for doc in documents:
            result = await self.download_via_browser(doc['url'], doc['filename'], nog_id)
            downloaded.append(result)

        # 8b. Extract Tipos de Producto table (NEW)
        product_types = await self.extract_product_types()

        # 9. Tender data (with footer cleanup)
        full_text = await self.page.evaluate("() => document.body.innerText")

        footer_keywords = [
            'ministerio de finanzas', 'direccion general', 'adquisiciones del estado',
            'redes sociales', 'guatecompras.gt pertenece', 'administradorgc',
            'pbx', '8 av.', 'ciudad de guatemala'
        ]

        tender_data = await self.page.evaluate(r"""
            () => {
                const result = {};
                document.querySelectorAll('div.row').forEach(row => {
                    const cols = row.querySelectorAll('[class*="col-"]');
                    if (cols.length >= 2) {
                        const label = cols[0].innerText.trim().replace(/[:\s]+$/, '');
                        const value = cols[1].innerText.trim();
                        if (label && value && !result[label]) result[label] = value;
                    }
                });
                return result;
            }
        """)

        # Remove footer junk
        tender_data = {
            k: v for k, v in tender_data.items()
            if not any(kw in k.lower() for kw in footer_keywords)
            and not any(kw in v.lower() for kw in footer_keywords)
        }

        # 10. Click Action History tab
        print("\nExtracting Action History...")
        await self.page.evaluate("""
            () => {
                const allLinks = document.querySelectorAll('a, li > a, .nav-tabs a');
                const keywords = ['action history', 'historial de acciones', 'historial'];
                for (const a of allLinks) {
                    const txt = a.innerText.toLowerCase().trim();
                    if (keywords.some(k => txt.includes(k))) {
                        a.click();
                        return;
                    }
                }
            }
        """)
        await self.page.wait_for_timeout(2000)

        # Save screenshot of Action History
        nog_folder = os.path.join(DOWNLOAD_DIR, str(nog_id))
        os.makedirs(nog_folder, exist_ok=True)
        screenshot_path = os.path.join(nog_folder, f"{nog_id}_action_history.png")
        await self.page.screenshot(path=screenshot_path, full_page=True)
        print(f"  Screenshot saved: {screenshot_path}")

        # Extract Action History data
        action_history = await self.page.evaluate("""
            () => {
                const actions = [];
                const rows = document.querySelectorAll('table tr');
                rows.forEach(row => {
                    const cells = row.querySelectorAll('td');
                    if (cells.length >= 3) {
                        const no = cells[0].innerText.trim();
                        const action = cells[1].innerText.trim();
                        const description = cells[2].innerText.trim();

                        if (no && !isNaN(no)) {
                            // Extract document links
                            const links = [];
                            cells[2].querySelectorAll('a[href*="/concursos/files/"]').forEach(a => {
                                links.push({
                                    text: a.innerText.trim(),
                                    url: 'https://www.guatecompras.gt' + a.getAttribute('href')
                                });
                            });

                            // Extract bidders
                            const bidders = [];
                            cells[2].querySelectorAll('table tr').forEach(bRow => {
                                const bCells = bRow.querySelectorAll('td');
                                if (bCells.length >= 1) {
                                    const supplier = bCells[0].innerText.trim();
                                    if (supplier && supplier.length > 3) {
                                        bidders.push(supplier);
                                    }
                                }
                            });

                            actions.push({
                                no: parseInt(no),
                                action: action,
                                description: description,
                                links: links,
                                bidders: bidders
                            });
                        }
                    }
                });
                return actions.sort((a, b) => a.no - b.no);
            }
        """)

        print(f"  Found {len(action_history)} action history entries")
        for a in action_history:
            print(f"  [{a['no']}] {a['action'][:60]}")

        success_count = sum(1 for d in downloaded if d.get('success'))
        print(f"\n===== Done: {success_count}/{len(documents)} docs downloaded =====\n")

        return {
            "nog_id": nog_id,
            "status": "success",
            "url": self.page.url,
            "documents_found": len(documents),
            "documents_downloaded": success_count,
            "documents": downloaded,
            "documents_path": f"{DOWNLOAD_DIR}/{nog_id}",
            "tender_data": tender_data,
            "product_types": product_types,
            "action_history": action_history,
            "action_history_screenshot": screenshot_path,
            "full_text": full_text,
        }


async def run_scraper(nog_id):
    async with GuateComprasScraper() as scraper:
        return await scraper.scrape_nog(nog_id)


@app.route('/health', methods=['GET'])
def health():
    return jsonify({"status": "running"}), 200


@app.route('/scrape', methods=['POST'])
def scrape():
    try:
        data = request.get_json()
        if not data or 'nog_id' not in data:
            return jsonify({"status": "error", "message": "Missing nog_id"}), 400

        nog_id = str(data['nog_id']).strip()
        print(f"\nReceived NOG ID: {nog_id}")

        # Only ONE scrape at a time. A scrape can take 1-3 min but n8n fires
        # every 70s — without this lock, overlapping runs spawn multiple
        # browsers, starve the VPS, and cause timeouts/captcha failures.
        with scrape_lock:
            print(f"Starting scrape for NOG {nog_id}")
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            result = loop.run_until_complete(run_scraper(nog_id))
            loop.close()

        return jsonify(result), 200

    except Exception as e:
        print(f"Error: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route('/download/<nog_id>/<path:filename>', methods=['GET'])
def download_file(nog_id, filename):
    file_path = os.path.join(DOWNLOAD_DIR, str(nog_id), filename)
    if os.path.exists(file_path):
        return send_file(file_path, as_attachment=True)
    return jsonify({"error": "File not found"}), 404


if __name__ == "__main__":
    print(f"GuateCompras Scraper — Port {PORT}")
    print(f"Docs saved to: {DOWNLOAD_DIR}\n")
    app.run(host='0.0.0.0', port=PORT, debug=False)
