import os, json, logging, re, io, urllib.request, base64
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
def log(m): print(m, flush=True)

TOKEN = os.getenv("BOT_TOKEN")
SHEET_ID = os.getenv("SHEET_ID")
GOOGLE_JSON = os.getenv("GOOGLE_CREDENTIALS_JSON")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
OPENROUTER_KEY = os.getenv("OPENROUTER_KEY", "")

creds = Credentials.from_service_account_info(json.loads(GOOGLE_JSON), scopes=["https://www.googleapis.com/auth/spreadsheets"])
client = gspread.authorize(creds)
sheet = client.open_by_key(SHEET_ID).sheet1
pending_data = {}

def is_admin(uid): return uid == ADMIN_ID

def parse_price(s):
    nums = re.findall(r'\d+', str(s).replace(',', ''))
    return int(nums[0]) if nums else 999999999

def fix_price(raw):
    # "1,300.00" -> "1300" مش "130000"
    # "29,500.00" -> "29500" مش "2950000"
    s = str(raw).replace(",", "").strip()
    if "." in s:
        s = s.split(".")[0]
    nums = re.findall(r'\d+', s)
    if not nums: return ""
    return nums[0]

def is_arabic(text):
    return any('\u0600' <= c <= '\u06FF' for c in text)

# ===== 1 - OXR : بيقرا PDF نص وصور - مجاني بدون مفتاح =====
def call_oxr(pdf_bytes):
    boundary = "----OXRBoundary123"
    body = b""
    body += f"--{boundary}\r\n".encode()
    body += b'Content-Disposition: form-data; name="file"; filename="doc.pdf"\r\n'
    body += b"Content-Type: application/pdf\r\n\r\n"
    body += pdf_bytes + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        "https://free-oxr.somark.ai/api/v1/parse/sync",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "Authorization": "Bearer dummy"}
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        res = json.loads(resp.read().decode())
        txt = ""
        if isinstance(res, dict):
            for k in ["markdown", "md", "text", "content", "result"]:
                if k in res and isinstance(res[k], str): txt += res[k] + "\n"
            if "data" in res and isinstance(res["data"], dict):
                for k in ["markdown", "md", "text"]:
                    if k in res["data"]: txt += str(res["data"][k]) + "\n"
            if not txt:
                txt = json.dumps(res, ensure_ascii=False)[:20000]
        log(f"OXR len: {len(txt)}")
        return txt

# ===== 2 - تحسين الصورة =====
def enhance_image(img_bytes):
    img = Image.open(io.BytesIO(img_bytes)).convert("L")
    img = img.resize((img.width*2, img.height*2))
    img = ImageEnhance.Contrast(img).enhance(1.8)
    img = ImageEnhance.Sharpness(img).enhance(2.0)
    buf = io.BytesIO(); img.save(buf, format="PNG")
    return buf.getvalue()

# ===== 3 - OpenRouter Free Router + Nemotron Vision =====
def call_openrouter_free(prompt, img_b64=None):
    url = "https://openrouter.ai/api/v1/chat/completions"
    if img_b64:
        payload = json.dumps({
            "model": "nvidia/nemotron-3.5-super-vl:free",
            "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img_b64}"}}]}],
            "temperature": 0.1, "max_tokens": 12000
        }).encode()
    else:
        payload = json.dumps({
            "model": "openrouter/free",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1, "max_tokens": 12000
        }).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json", "Authorization": f"Bearer {OPENROUTER_KEY}"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        res = json.loads(resp.read().decode())
        return res["choices"][0]["message"]["content"]

def parse_ai_text(text, supplier):
    items = []
    for line in text.split("\n"):
        line = line.strip().replace("*","").replace("**","")
        if "|" not in line: continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 4: continue
        while len(parts) < 6: parts.append("")
        trade, sci, pack, price, company, expiry = parts[:6]
        price = fix_price(price)
        if not trade or not price or len(trade) < 2: continue
        if "الاسم" in trade or "trade" in trade.lower(): continue
        items.append([trade, sci, pack, price, company or supplier, supplier, expiry])
    return items

def clean_with_ai(all_text, supplier):
    # قسم النص - 8000 حرف عشان يقرا كل الصفحات
    chunks = []; cur = ""
    for line in all_text.split("\n"):
        if len(cur) + len(line) > 8000:
            chunks.append(cur); cur = line + "\n"
        else: cur += line + "\n"
    if cur: chunks.append(cur)
    log(f"Chunks: {len(chunks)}")
    all_items = []
    for i, ch in enumerate(chunks):
        prompt = f"""انت خبير أدوية السودان. المورد: {supplier}
استخرج كل دواء، بما فيهو الأدوية العربية، سطر واحد فقط:
الاسم التجاري | الاسم العلمي | العبوة | السعر | الشركة | تاريخ الانتهاء
قواعد مهمة:
- السعر رقم فقط بدون فاصلة وبدون .00 - مثال: 1300 مش 130000، و 29500 مش 2950000
- لو الاسم عربي، اكتبو عربي زي ما هو، مثلا: رباط ضاغط بني | | Dozen | 38088 | | 2028/11/30
- لا تنسى أي صنف، اقرأ كل السطور
- لا تكرر الصنف
النص:
{ch}
"""
        try:
            t = call_openrouter_free(prompt)
            log(f"Chunk {i+1} OK: {t[:200]}")
            if t: all_items.extend(parse_ai_text(t, supplier))
        except Exception as e: log(f"Chunk {i+1} error: {e}")
    return all_items

def delete_old(supplier):
    try:
        rows = sheet.get_all_values()
        dels = []
        for idx, r in enumerate(rows, start=1):
            if idx == 1: continue
            if len(r) > 5 and r[5].strip() == supplier.strip(): dels.append(idx)
        for idx in reversed(dels): sheet.delete_rows(idx)
        return len(dels)
    except Exception as e: log(f"delete error: {e}"); return 0

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if is_admin(update.effective_user.id):
        await update.message.reply_text(f"أهلاً يا أدمن 👑\n\nبوت جديد نضيف ⚡\nOXR للـ PDF + OpenRouter Free + Vision للصور\nبيقرا عربي وانجليزي، وكل الصفحات\nبدون Groq وبدون Gemini وبدون Claude\n\nارسل أي PDF - نص أو صور - وحأقراهو.")
    else:
        await update.message.reply_text("أهلاً بيك 💊\nاكتب اسم الدواء.\nمثال: بنادول")

async def search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q_raw = update.message.text.strip(); q = q_raw.lower()
    if q.startswith("/"): return
    if q in ["نعم", "yes", "ايوا", "ايوه"]:
        if not is_admin(update.effective_user.id): await update.message.reply_text("للأدمن بس 🙏"); return
        data = pending_data.get(update.effective_user.id)
        if not data: await update.message.reply_text("ما في ملف معلق."); return
        items = data["items"]; supplier = data["supplier"]
        deleted = delete_old(supplier)
        rows_to_add = [[t,s,p,pr,c,supplier,e] for t,s,p,pr,c,_,e in items]
        for k in range(0, len(rows_to_add), 100): sheet.append_rows(rows_to_add[k:k+100])
        await update.message.reply_text(f"تم ✅ مسحت {deleted} قديم، ورفعت {len(rows_to_add)} صنف من {supplier}.")
        pending_data.pop(update.effective_user.id, None); return
    if q in ["لا", "no"]:
        pending_data.pop(update.effective_user.id, None); await update.message.reply_text("تمام، لغيت."); return
    drug_q = q; sup_f = ""
    if "@" in q:
        p = q.split("@", 1); drug_q = p[0].strip(); sup_f = p[1].strip()
    try:
        rows = sheet.get_all_values()[1:]; found = []
        for r in rows:
            if not r: continue
            md = drug_q in r[0].lower() or (len(r)>1 and drug_q in r[1].lower())
            ms = True
            if sup_f: ms = len(r)>5 and sup_f in r[5].lower()
            if md and ms: found.append(r)
        if not found: await update.message.reply_text(f"ما لقيت '{q_raw}' 😔"); return
        found.sort(key=lambda r: parse_price(r[3] if len(r)>3 else ""))
        msg = f"نتائج '{drug_q}' 👇\n\n"
        for r in found[:20]:
            msg += f"💊 {r[0]}\n🧪 {r[1] if len(r)>1 else ''}\n📦 {r[2] if len(r)>2 else ''}\n💰 {r[3] if len(r)>3 else ''} ج\n🏭 {r[4] if len(r)>4 else ''} | 🏪 {r[5] if len(r)>5 else ''}\n---\n"
        await update.message.reply_text(msg)
    except Exception as e: await update.message.reply_text(f"خطأ: {e}")

async def handle_pdf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id): await update.message.reply_text("للأدمن بس 🙏"); return
    doc = update.message.document
    if not doc or not doc.file_name.lower().endswith('.pdf'): await update.message.reply_text("ارسل PDF بس 🙏"); return
    supplier = doc.file_name.replace('.pdf','').replace('.PDF','').strip()
    supplier = re.sub(r'^\(\d+\)\s*\d+_', '', supplier).strip()
    await update.message.reply_text(f"وصلني {supplier}، بقرا فيهو بـ OXR + Vision... ⚡")
    try:
        f = await doc.get_file(); buf = io.BytesIO(); await f.download_to_memory(buf); pdf_bytes = buf.getvalue()
        all_text = ""
        try:
            all_text = call_oxr(pdf_bytes)
            log(f"OXR text len: {len(all_text)}")
        except Exception as e: log(f"OXR error: {e}")
        if len(all_text.strip()) < 200:
            log("OXR ضعيف، نجرب pdfplumber")
            with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
                for page in pdf.pages: all_text += (page.extract_text() or "") + "\n"
            log(f"pdfplumber len: {len(all_text)}")
        items = []
        if len(all_text.strip()) > 500:
            log("Mode: TEXT via OXR")
            items = clean_with_ai(all_text, supplier)
        else:
            log("Mode: IMAGE - Vision")
            await update.message.reply_text("الملف صور، حأحولو لصور وأقراهو بـ Vision 👀...")
            doc_pdf = fitz.open(stream=pdf_bytes, filetype="pdf")
            for page_num, page in enumerate(doc_pdf):
                pix = page.get_pixmap(dpi=250)
                enhanced = enhance_image(pix.tobytes("png"))
                b64 = base64.b64encode(enhanced).decode()
                prompt = f"""انت خبير أدوية السودان. المورد: {supplier}
هذه صورة قائمة أسعار، اقرأ كل دواء بما فيهو العربي، سطر واحد فقط:
الاسم التجاري | الاسم العلمي | العبوة | السعر | الشركة | تاريخ الانتهاء
السعر رقم فقط بدون فاصلة وبدون .00 - مثال: 1300 مش 130000
لو الاسم عربي اكتبو عربي زي ما هو.
"""
                try:
                    t = call_openrouter_free(prompt, img_b64=b64)
                    log(f"Vision page {page_num+1} OK: {t[:200]}")
                    items.extend(parse_ai_text(t, supplier))
                except Exception as e: log(f"Vision error page {page_num+1}: {e}")
        if not items:
            await update.message.reply_text("ما قدرت أقرا الملف 😔\nصور لي Logs")
            return
        pending_data[update.effective_user.id] = {"items": items, "supplier": supplier}
        # Preview: عربي + انجليزي عشان نتأكد قبل الرفع
        arabic_items = [x for x in items if is_arabic(x[0])]
        preview_ar = "\n".join([f"💊 {t} | 💰 {pr}" for t,s,p,pr,c,_,_ in arabic_items[:10]])
        preview_en = "\n".join([f"💊 {t} | 💰 {pr}" for t,s,p,pr,c,_,_ in items[:10]])
        await update.message.reply_text(f"قرا {len(items)} صنف من {supplier}.\n\nعربي ({len(arabic_items)}):\n{preview_ar if preview_ar else 'ما لقى عربي'}\n\nانجليزي أول 10:\n{preview_en}\n\nلو كويسة اكتب `نعم` عشان أرفع.\nلو ما كويسة اكتب `لا`.")
    except Exception as e: await update.message.reply_text(f"خطأ: {e}")

if __name__ == "__main__":
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.Document.PDF, handle_pdf))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    app.run_polling(drop_pending_updates=True)
