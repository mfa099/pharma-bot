import os, json, logging, re, io, urllib.request, base64, sys
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters
from google.oauth2.service_account import Credentials
import gspread
import pdfplumber
try:
    import pymupdf as fitz
except:
    import fitz
from PIL import Image, ImageEnhance

logging.basicConfig(level=logging.INFO)
def log(msg):
    print(msg, flush=True)

TOKEN = os.getenv("BOT_TOKEN")
SHEET_ID = os.getenv("SHEET_ID")
GOOGLE_JSON = os.getenv("GOOGLE_CREDENTIALS_JSON")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
GROQ_KEY = os.getenv("GROQ_API_KEY", "")
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "")
OPENROUTER_KEY = os.getenv("OPENROUTER_KEY", "")
OCR_KEY = os.getenv("OCR_SPACE_KEY", "helloworld")

creds = Credentials.from_service_account_info(json.loads(GOOGLE_JSON), scopes=["https://www.googleapis.com/auth/spreadsheets"])
client = gspread.authorize(creds)
sheet = client.open_by_key(SHEET_ID).sheet1
pending_data = {}

def is_admin(uid): return uid == ADMIN_ID
def parse_price(s):
    nums = re.findall(r'\d+', str(s).replace(',', ''))
    return int(nums[0]) if nums else 999999999

def enhance_image(img_bytes):
    img = Image.open(io.BytesIO(img_bytes)).convert("L")
    img = img.resize((img.width*2, img.height*2))
    img = ImageEnhance.Contrast(img).enhance(1.8)
    img = ImageEnhance.Sharpness(img).enhance(2.0)
    buf = io.BytesIO(); img.save(buf, format="PNG")
    return buf.getvalue()

def call_ocr(img_bytes):
    import urllib.parse
    b64 = base64.b64encode(img_bytes).decode()
    data = urllib.parse.urlencode({"apikey": OCR_KEY, "base64Image": f"data:image/png;base64,{b64}", "language": "ara", "isOverlayRequired": False, "OCREngine": 2}).encode()
    req = urllib.request.Request("https://api.ocr.space/parse/image", data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        res = json.loads(resp.read().decode())
        txt = ""
        for r in res.get("ParsedResults", []):
            txt += r.get("ParsedText", "") + "\n"
        return txt

def call_vision(img_b64, supplier):
    url = "https://openrouter.ai/api/v1/chat/completions"
    prompt = f"""انت خبير قراءة قوائم أسعار أدوية في السودان. المورد: {supplier}
هذه صورة محسنة من قائمة أسعار، اقرأ كل دواء واكتبه سطر واحد فقط:
الاسم التجاري | الاسم العلمي | العبوة | السعر | الشركة | تاريخ الانتهاء
السعر رقم فقط، بدون شرح.
"""
    payload = json.dumps({"model": "google/gemma-3-27b-it:free", "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img_b64}"}}]}], "temperature": 0.1, "max_tokens": 6000}).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json", "Authorization": f"Bearer {OPENROUTER_KEY}"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        res = json.loads(resp.read().decode())
        return res["choices"][0]["message"]["content"]

def call_openrouter_text(prompt):
    url = "https://openrouter.ai/api/v1/chat/completions"
    # ✅ مصلح - كان ناقص meta-llama/llama-
    payload = json.dumps({"model": "meta-llama/llama-3.3-70b-instruct:free", "messages": [{"role": "user", "content": prompt}], "temperature": 0.1, "max_tokens": 6000}).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json", "Authorization": f"Bearer {OPENROUTER_KEY}"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        res = json.loads(resp.read().decode())
        return res["choices"][0]["message"]["content"]

def call_groq(prompt):
    url = "https://api.groq.com/openai/v1/chat/completions"
    payload = json.dumps({"model": "llama-3.3-70b-versatile", "messages": [{"role": "user", "content": prompt}], "temperature": 0.1, "max_tokens": 6000}).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json", "Authorization": f"Bearer {GROQ_KEY}"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        res = json.loads(resp.read().decode())
        return res["choices"][0]["message"]["content"]

def call_gemini(prompt):
    # ✅ مصلح - من 2.0 لـ 2.5
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_KEY}"
    data = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        res = json.loads(resp.read().decode())
        return res["candidates"][0]["content"]["parts"][0]["text"]

def call_ai_text(prompt):
    if OPENROUTER_KEY:
        try:
            t = call_openrouter_text(prompt)
            log(f"OpenRouter OK: {t[:200]}")
            if t and "|" in t: return t
        except Exception as e: log(f"OpenRouter error: {e}")
    if GROQ_KEY:
        try:
            t = call_groq(prompt)
            log(f"Groq OK: {t[:200]}")
            if t and "|" in t: return t
        except Exception as e: log(f"Groq error: {e}")
    if GEMINI_KEY:
        try:
            t = call_gemini(prompt)
            log(f"Gemini OK: {t[:200]}")
            return t
        except Exception as e: log(f"Gemini error: {e}")
    return None

def parse_ai_text(text, supplier):
    items = []
    for line in text.split("\n"):
        line = line.strip().replace("*","").replace("**","")
        if "|" not in line: continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 4: continue
        while len(parts) < 6: parts.append("")
        trade, sci, pack, price, company, expiry = parts[:6]
        price = re.sub(r'[^0-9]', '', price)
        if not trade or not price or len(trade) < 2: continue
        if "الاسم" in trade or "trade" in trade.lower(): continue
        items.append([trade, sci, pack, price, company or supplier, supplier, expiry])
    return items

def clean_text_with_ai(all_text, supplier):
    chunks = []; cur = ""
    for line in all_text.split("\n"):
        if len(cur) + len(line) > 4000: chunks.append(cur); cur = line + "\n"
        else: cur += line + "\n"
    if cur: chunks.append(cur)
    all_items = []
    for ch in chunks:
        prompt = f"""انت خبير أدوية السودان. المورد: {supplier}
استخرج كل دواء سطر واحد فقط:
الاسم التجاري | الاسم العلمي | العبوة | السعر | الشركة | تاريخ الانتهاء
السعر رقم فقط.
النص:
{ch}
"""
        text = call_ai_text(prompt)
        if text: all_items.extend(parse_ai_text(text, supplier))
    return all_items

def delete_old_supplier(supplier):
    try:
        rows = sheet.get_all_values()
        to_delete = []
        for idx, r in enumerate(rows, start=1):
            if idx == 1: continue
            if len(r) > 5 and r[5].strip() == supplier.strip(): to_delete.append(idx)
        for idx in reversed(to_delete): sheet.delete_rows(idx)
        return len(to_delete)
    except Exception as e: log(f"delete error: {e}"); return 0

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if is_admin(update.effective_user.id):
        await update.message.reply_text(f"أهلاً يا أدمن 👑\n\nالبوت بيقرا كل حاجة ⚡\nنص + تحسين صور + OCR + Vision\nOpenRouter + Groq 70b + Gemini 2.5\n\nارسل أي PDF - نص أو صور - وحأقراهو.")
    else:
        await update.message.reply_text("أهلاً بيك في بوت مقارنة أسعار الأدوية 💊\n\nاكتب اسم الدواء.\nمثال: بنادول")

async def search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query_raw = update.message.text.strip(); query = query_raw.lower()
    if query.startswith("/"): return
    if query in ["نعم", "yes", "ايوا", "ايوه", "نعم ارفع"]:
        if not is_admin(update.effective_user.id): await update.message.reply_text("عذراً، الرفع للأدمن بس 🙏"); return
        data = pending_data.get(update.effective_user.id)
        if not data: await update.message.reply_text("ما في ملف معلق، ارسل PDF أول."); return
        items = data["items"]; supplier = data["supplier"]
        await update.message.reply_text(f"تمام، حأمسح القديم حق {supplier} وأرفع الجديد...")
        deleted = delete_old_supplier(supplier)
        try:
            rows_to_add = [[t,s,p,pr,c,supplier,e] for t,s,p,pr,c,_,e in items]
            for k in range(0, len(rows_to_add), 100): sheet.append_rows(rows_to_add[k:k+100])
            await update.message.reply_text(f"تم ✅ مسحت {deleted} قديم، ورفعت {len(rows_to_add)} صنف من {supplier}.")
        except Exception as e: await update.message.reply_text(f"ما قدرت أرفع: {e}")
        pending_data.pop(update.effective_user.id, None); return
    if query in ["لا", "no"]:
        pending_data.pop(update.effective_user.id, None); await update.message.reply_text("تمام، لغيت الرفع."); return
    drug_query = query; supplier_filter = ""
    if "@" in query:
        parts = query.split("@", 1); drug_query = parts[0].strip(); supplier_filter = parts[1].strip()
    try:
        rows = sheet.get_all_values()[1:]; found = []
        for r in rows:
            if not r: continue
            match_drug = drug_query in r[0].lower() or (len(r)>1 and drug_query in r[1].lower())
            match_sup = True
            if supplier_filter: match_sup = len(r)>5 and supplier_filter in r[5].lower()
            if match_drug and match_sup: found.append(r)
        if not found: await update.message.reply_text(f"ما لقيت '{query_raw}' 😔"); return
        found.sort(key=lambda r: parse_price(r[3] if len(r) > 3 else ""))
        msg = f"نتائج '{drug_query}' - من الأرخص للأغلى 👇\n\n"
        for r in found[:20]:
            trade = r[0] if len(r)>0 else ""; sci = r[1] if len(r)>1 else ""; pack = r[2] if len(r)>2 else ""
            price = r[3] if len(r)>3 else ""; company = r[4] if len(r)>4 else ""; supplier = r[5] if len(r)>5 else ""; expiry = r[6] if len(r)>6 else ""
            msg += f"💊 {trade}\n🧪 {sci}\n📦 {pack}\n💰 {price} ج\n🏭 {company} | 🏪 {supplier}\n"
            if expiry: msg += f"📅 {expiry}\n"
            msg += "---\n"
        await update.message.reply_text(msg)
    except Exception as e: await update.message.reply_text(f"حصل خطأ: {e}")

async def handle_pdf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id): await update.message.reply_text("عذراً، رفع الملفات للأدمن بس 🙏"); return
    doc = update.message.document
    if not doc or not doc.file_name.lower().endswith('.pdf'): await update.message.reply_text("ارسل ملف PDF بس 🙏"); return
    supplier = doc.file_name.replace('.pdf','').replace('.PDF','').strip()
    supplier = re.sub(r'^\(\d+\)\s*\d+_', '', supplier).strip()
    await update.message.reply_text(f"وصلني {supplier}، بقرا فيهو بكل الطرق... نص + تحسين + OCR + Vision ⚡")
    try:
        f = await doc.get_file(); buf = io.BytesIO(); await f.download_to_memory(buf); pdf_bytes = buf.getvalue()
        all_text = ""
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for page in pdf.pages: all_text += (page.extract_text() or "") + "\n"
        log(f"PDF text len: {len(all_text)}")
        items = []
        if len(all_text.strip()) > 500:
            log("Mode: TEXT"); items = clean_text_with_ai(all_text, supplier)
        else:
            log("Mode: IMAGE - Enhance + OCR + Vision")
            await update.message.reply_text("الملف صور، حأحسن الصور وأقراها بـ OCR و Vision 👀...")
            doc_pdf = fitz.open(stream=pdf_bytes, filetype="pdf")
            for page_num, page in enumerate(doc_pdf):
                if page_num >= 20: break
                pix = page.get_pixmap(dpi=250)
                raw_img = pix.tobytes("png")
                enhanced = enhance_image(raw_img)
                log(f"Page {page_num+1}: enhanced")
                ocr_text = ""
                try:
                    ocr_text = call_ocr(enhanced)
                    log(f"OCR page {page_num+1} len: {len(ocr_text)}")
                except Exception as e: log(f"OCR error: {e}")
                page_items = []
                if len(ocr_text.strip()) > 100:
                    page_items = clean_text_with_ai(ocr_text, supplier)
                    log(f"OCR items: {len(page_items)}")
                if len(page_items) < 3:
                    log(f"Page {page_num+1}: OCR ضعيف، نجرب Vision")
                    try:
                        b64 = base64.b64encode(enhanced).decode()
                        v_text = call_vision(b64, supplier)
                        log(f"Vision raw: {v_text[:300]}")
                        v_items = parse_ai_text(v_text, supplier)
                        log(f"Vision items: {len(v_items)}")
                        page_items.extend(v_items)
                    except Exception as e: log(f"Vision error: {e}")
                items.extend(page_items)
        if not items:
            await update.message.reply_text("ما قدرت أقرا الملف بكل الطرق 😔\nصور لي Logs - سطر Vision error")
            return
        pending_data[update.effective_user.id] = {"items": items, "supplier": supplier}
        preview = "\n".join([f"💊 {t} | 🧪 {s} | 📦 {p} | 💰 {pr}" for t,s,p,pr,c,_,_ in items[:15]])
        await update.message.reply_text(f"قرا {len(items)} صنف من {supplier}.\n\nأول 15:\n{preview}\n\nلو كويسة اكتب `نعم` عشان أرفع.\nلو ما كويسة اكتب `لا`.")
    except Exception as e: await update.message.reply_text(f"ما قدرت أقرا الملف: {e}")

async def photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("وصلتني الصورة ✅")

if __name__ == "__main__":
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.PHOTO, photo))
    app.add_handler(MessageHandler(filters.Document.PDF, handle_pdf))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    app.run_polling(drop_pending_updates=True)
