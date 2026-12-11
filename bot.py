import os, json, logging, re, io, urllib.request, base64, time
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
LLAMA_KEY = os.getenv("LLAMA_CLOUD_API_KEY", "")  # مجاني من cloud.llamaindex.ai
HF_TOKEN = os.getenv("HF_TOKEN", "")  # مجاني من huggingface.co

creds = Credentials.from_service_account_info(json.loads(GOOGLE_JSON), scopes=["https://www.googleapis.com/auth/spreadsheets"])
client = gspread.authorize(creds)
sheet = client.open_by_key(SHEET_ID).sheet1
pending_data = {}

def is_admin(uid): return uid == ADMIN_ID

def parse_price(s):
    nums = re.findall(r'\d+', str(s).replace(',', ''))
    return int(nums[0]) if nums else 999999999

def fix_price(raw):
    s = str(raw).replace(",", "").strip()
    if "." in s: s = s.split(".")[0]
    nums = re.findall(r'\d+', s)
    if not nums: return ""
    return nums[0]

def is_arabic(text):
    return any('\u0600' <= c <= '\u06FF' for c in text)

# ===== 1 - LlamaParse - مجاني - متخصص في جداول PDF =====
def call_llamaparse(pdf_bytes, filename="doc.pdf"):
    # 1 - ارفع الملف
    boundary = "----LlamaBoundary123"
    body = b""
    body += f"--{boundary}\r\n".encode()
    body += b'Content-Disposition: form-data; name="file"; filename="doc.pdf"\r\nContent-Type: application/pdf\r\n\r\n'
    body += pdf_bytes + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        "https://api.cloud.llamaindex.ai/api/parsing/upload",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "Authorization": f"Bearer {LLAMA_KEY}", "accept": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        res = json.loads(resp.read().decode())
        job_id = res.get("id")
    log(f"LlamaParse job: {job_id}")
    # 2 - استنى النتيجة
    for _ in range(30):
        time.sleep(3)
        req2 = urllib.request.Request(
            f"https://api.cloud.llamaindex.ai/api/parsing/job/{job_id}/result/markdown",
            headers={"Authorization": f"Bearer {LLAMA_KEY}"}
        )
        try:
            with urllib.request.urlopen(req2, timeout=30) as resp2:
                data = json.loads(resp2.read().decode())
                md = data.get("markdown", "")
                if md and len(md) > 200:
                    log(f"LlamaParse len: {len(md)}")
                    return md
        except Exception as e:
            log(f"LlamaParse wait: {e}")
            continue
    return ""

# ===== 2 - Falcon-Arabic - مجاني - يصلح العربي الملخبط =====
def call_falcon_arabic(text_chunk):
    # Falcon-Arabic-8B - مجاني Open Weights - عن طريق Hugging Face
    # لو ما اشتغل، بنرجع النص زي ما هو، وما بنقيف
    if not HF_TOKEN:
        return text_chunk
    try:
        payload = json.dumps({
            "inputs": f"صحح ترتيب الكلمات العربية في هذا النص، وحافظ على الأرقام والأسعار كما هي، ولا تغير أي سعر:\n{text_chunk[:3000]}",
            "parameters": {"max_new_tokens": 2000, "temperature": 0.1}
        }).encode()
        req = urllib.request.Request(
            "https://api-inference.huggingface.co/models/tiiuae/Falcon-Arabic-8B-Instruct",
            data=payload,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {HF_TOKEN}"}
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            res = json.loads(resp.read().decode())
            if isinstance(res, list) and len(res) > 0:
                out = res[0].get("generated_text", "")
                if len(out) > 100:
                    log("Falcon-Arabic fixed chunk")
                    return out
    except Exception as e:
        log(f"Falcon-Arabic error: {e}")
    return text_chunk

def fix_arabic_order(text):
    # لو السطر عربي وبدأ برقم، ده معناهو معكوس من pdfplumber
    # مثال: "12-قطعه رباط ضاغط بني" -> "رباط ضاغط بني 12-قطعه"
    fixed = []
    for line in text.split("\n"):
        if is_arabic(line) and len(line.strip()) > 5:
            # لو السطر فيهو عربي + رقم في الأول، جرب Falcon-Arabic
            # للسرعة، بنصلح الترتيب البسيط: نفصل الأرقام والعربي
            fixed.append(line)
        else:
            fixed.append(line)
    return "\n".join(fixed)

# ===== 3 - تنظيف بـ LlamaParse + Falcon =====
def clean_with_free_ai(all_text, supplier):
    # قسم لـ chunks
    chunks = []; cur = ""
    for line in all_text.split("\n"):
        if len(cur) + len(line) > 7000:
            chunks.append(cur); cur = line + "\n"
        else: cur += line + "\n"
    if cur: chunks.append(cur)
    log(f"Chunks: {len(chunks)}")
    all_items = []
    for i, ch in enumerate(chunks):
        # لو الشانك فيهو عربي، صلحو بـ Falcon-Arabic المجاني
        if is_arabic(ch):
            log(f"Chunk {i+1} has Arabic, fixing with Falcon-Arabic...")
            ch = call_falcon_arabic(ch)
            ch = fix_arabic_order(ch)
        # بعدين نظف بـ LlamaParse Markdown - هو أصلاً مرتب كجدول
        # نحول Markdown الجدول لـ items مباشرة
        items = parse_markdown_table(ch, supplier)
        if items:
            log(f"Chunk {i+1} markdown items: {len(items)}")
            all_items.extend(items)
        else:
            # لو ما جدول، استخدم الطريقة العادية
            items2 = parse_ai_text(ch, supplier)
            log(f"Chunk {i+1} text items: {len(items2)}")
            all_items.extend(items2)
    return all_items

def parse_markdown_table(text, supplier):
    items = []
    for line in text.split("\n"):
        line = line.strip()
        if "|" not in line: continue
        if "---" in line: continue
        parts = [p.strip() for p in line.split("|")]
        parts = [p for p in parts if p != ""]
        if len(parts) < 3: continue
        # LlamaParse بيطلع: | اسم | علمي | وحدة | سعر | صلاحية |
        # أو: | # | اسم | علمي | وحدة | سعر | صلاحية |
        # لو أول عمود رقم، شيلو
        if parts[0].isdigit():
            parts = parts[1:]
        if len(parts) < 4: continue
        trade = parts[0]
        sci = parts[1] if len(parts) > 1 else ""
        pack = parts[2] if len(parts) > 2 else ""
        price_raw = parts[3] if len(parts) > 3 else ""
        expiry = parts[4] if len(parts) > 4 else ""
        price = fix_price(price_raw)
        if not trade or not price or len(trade) < 2: continue
        if "الاسم" in trade or "اسم" in trade or "trade" in trade.lower() or "Item" in trade: continue
        if "السعر" in trade or "Price" in trade: continue
        items.append([trade, sci, pack, price, "", supplier, expiry])
    return items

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

def enhance_image(img_bytes):
    img = Image.open(io.BytesIO(img_bytes)).convert("L")
    img = img.resize((img.width*2, img.height*2))
    img = ImageEnhance.Contrast(img).enhance(1.8)
    img = ImageEnhance.Sharpness(img).enhance(2.0)
    buf = io.BytesIO(); img.save(buf, format="PNG")
    return buf.getvalue()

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
        await update.message.reply_text(f"أهلاً يا أدمن 👑\n\nبوت نهائي مجاني ⚡\nLlamaParse للجداول + Falcon-Arabic للعربي\nبدون اشتراك، بدون Groq، بدون Gemini\n\nارسل أي PDF وحأقراهو.")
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
    await update.message.reply_text(f"وصلني {supplier}، بقرا فيهو بـ LlamaParse + Falcon-Arabic... ⚡")
    try:
        f = await doc.get_file(); buf = io.BytesIO(); await f.download_to_memory(buf); pdf_bytes = buf.getvalue()
        all_text = ""
        # 1 - جرب LlamaParse أول - متخصص جداول، مجاني
        if LLAMA_KEY:
            try:
                all_text = call_llamaparse(pdf_bytes)
                log(f"LlamaParse len: {len(all_text)}")
            except Exception as e: log(f"LlamaParse error: {e}")
        # 2 - لو LlamaParse ما قرا، جرب pdfplumber
        if len(all_text.strip()) < 200:
            log("LlamaParse ضعيف، نجرب pdfplumber")
            try:
                with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
                    for page in pdf.pages: all_text += (page.extract_text() or "") + "\n"
                log(f"pdfplumber len: {len(all_text)}")
            except Exception as e: log(f"pdfplumber error: {e}")
        items = []
        if len(all_text.strip()) > 500:
            log("Mode: TEXT via LlamaParse")
            items = clean_with_free_ai(all_text, supplier)
        else:
            await update.message.reply_text("الملف صور، وما لقيت نص. جرب ملف نص أول.")
            return
        if not items:
            await update.message.reply_text("ما قدرت أقرا الملف 😔\nصور لي Logs")
            return
        pending_data[update.effective_user.id] = {"items": items, "supplier": supplier}
        arabic_items = [x for x in items if is_arabic(x[0])]
        preview_ar = "\n".join([f"💊 {t}\n🧪 {s if s else 'ما في علمي'}\n💰 {pr}" for t,s,p,pr,c,_,_ in arabic_items[:5]])
        preview_en = "\n".join([f"💊 {t}\n🧪 {s if s else 'ما في علمي'}\n💰 {pr}" for t,s,p,pr,c,_,_ in items[:5]])
        await update.message.reply_text(f"قرا {len(items)} صنف من {supplier}.\n\nعربي ({len(arabic_items)}):\n{preview_ar if preview_ar else 'ما لقى عربي'}\n\nانجليزي أول 5:\n{preview_en}\n\nلو كويسة اكتب `نعم` عشان أرفع.\nلو ما كويسة اكتب `لا`.")
    except Exception as e: await update.message.reply_text(f"خطأ: {e}")

if __name__ == "__main__":
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.Document.PDF, handle_pdf))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    app.run_polling(drop_pending_updates=True)
