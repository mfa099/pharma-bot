import os, json, logging, re, io, urllib.request
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters
from google.oauth2.service_account import Credentials
import gspread
import pdfplumber

logging.basicConfig(level=logging.INFO)
TOKEN = os.getenv("BOT_TOKEN")
SHEET_ID = os.getenv("SHEET_ID")
GOOGLE_JSON = os.getenv("GOOGLE_CREDENTIALS_JSON")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
GROQ_KEY = os.getenv("GROQ_API_KEY", "")
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "")
OPENROUTER_KEY = os.getenv("OPENROUTER_KEY", "")

creds = Credentials.from_service_account_info(json.loads(GOOGLE_JSON), scopes=["https://www.googleapis.com/auth/spreadsheets"])
client = gspread.authorize(creds)
sheet = client.open_by_key(SHEET_ID).sheet1
pending_data = {}

def is_admin(uid): return uid == ADMIN_ID

def parse_price(s):
    nums = re.findall(r'\d+', str(s).replace(',', ''))
    return int(nums[0]) if nums else 999999999

# ===== العقول الثلاثة =====
def call_openrouter(prompt):
    url = "https://openrouter.ai/api/v1/chat/completions"
    payload = json.dumps({
        "model": "deepseek/deepseek-chat-v3-0324:free",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": 6000
    }).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json", "Authorization": f"Bearer {OPENROUTER_KEY}", "HTTP-Referer": "https://render.com", "X-Title": "Pharma Bot"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        res = json.loads(resp.read().decode())
        return res["choices"][0]["message"]["content"]

def call_groq(prompt):
    url = "https://api.groq.com/openai/v1/chat/completions"
    payload = json.dumps({
        "model": "llama-3.3-70b-versatile",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": 6000
    }).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json", "Authorization": f"Bearer {GROQ_KEY}"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        res = json.loads(resp.read().decode())
        return res["choices"][0]["message"]["content"]

def call_gemini(prompt):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={GEMINI_KEY}"
    data = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        res = json.loads(resp.read().decode())
        return res["candidates"][0]["content"]["parts"][0]["text"]

def call_ai(prompt):
    # 1 - OpenRouter الأول - الأقوى
    if OPENROUTER_KEY:
        try:
            t = call_openrouter(prompt)
            print(f"OpenRouter OK: {t[:200]}")
            if t and "|" in t: return t
        except Exception as e:
            print(f"OpenRouter error: {e}")
    # 2 - Groq الكبير 70b
    if GROQ_KEY:
        try:
            t = call_groq(prompt)
            print(f"Groq OK: {t[:200]}")
            if t and "|" in t: return t
        except Exception as e:
            print(f"Groq error: {e}")
    # 3 - Gemini احتياطي
    if GEMINI_KEY:
        try:
            t = call_gemini(prompt)
            print(f"Gemini OK: {t[:200]}")
            return t
        except Exception as e:
            print(f"Gemini error: {e}")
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
        if "قائمة" in trade or "اسعار" in trade: continue
        items.append([trade, sci, pack, price, company or supplier, supplier, expiry])
    return items

def clean_with_ai(all_text, supplier):
    chunks = []
    cur = ""
    for line in all_text.split("\n"):
        if len(cur) + len(line) > 4000:
            chunks.append(cur); cur = line + "\n"
        else:
            cur += line + "\n"
    if cur: chunks.append(cur)
    all_items = []
    for i, ch in enumerate(chunks):
        prompt = f"""انت خبير قراءة قوائم أسعار أدوية في السودان.
المورد: {supplier}
النص التالي من PDF وقد يكون ملخبط في العربي.
استخرج كل دواء في سطر واحد فقط بهذا الشكل، بدون أي شرح أو مقدمة:
الاسم التجاري | الاسم العلمي | العبوة | السعر | الشركة | تاريخ الانتهاء
قواعد: أصلح العربي واكتبه مقروء، السعر رقم فقط، لو ما في تاريخ اكتب فارغ، تجاهل أي سطر ما دواء.
النص:
{ch}
"""
        print(f"AI chunk {i+1}/{len(chunks)}")
        text = call_ai(prompt)
        if text:
            items = parse_ai_text(text, supplier)
            print(f"Chunk items: {len(items)}")
            all_items.extend(items)
    return all_items

def delete_old_supplier(supplier):
    try:
        rows = sheet.get_all_values()
        to_delete = []
        for idx, r in enumerate(rows, start=1):
            if idx == 1: continue
            if len(r) > 5 and r[5].strip() == supplier.strip():
                to_delete.append(idx)
        for idx in reversed(to_delete):
            sheet.delete_rows(idx)
        return len(to_delete)
    except Exception as e:
        print(f"delete error: {e}")
        return 0

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if is_admin(update.effective_user.id):
        await update.message.reply_text(f"أهلاً يا أدمن 👑\nID بتاعك: {update.effective_user.id}\n\nالبوت مربوط بـ 3 عقول ⚡\nOpenRouter + Groq 70b + Gemini\n\nارسل PDF وحأقراهو وأنظمو ليك، وانت توافق قبل الرفع.")
    else:
        await update.message.reply_text("أهلاً بيك في بوت مقارنة أسعار الأدوية 💊\n\nاكتب اسم الدواء (تجاري أو علمي).\n\nمثال: بنادول")

async def search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query_raw = update.message.text.strip()
    query = query_raw.lower()
    if query.startswith("/"): return
    if query in ["نعم", "yes", "ايوا", "ايوه", "نعم ارفع"]:
        if not is_admin(update.effective_user.id):
            await update.message.reply_text("عذراً، الرفع للأدمن بس 🙏")
            return
        data = pending_data.get(update.effective_user.id)
        if not data:
            await update.message.reply_text("ما في ملف معلق، ارسل PDF أول.")
            return
        items = data["items"]; supplier = data["supplier"]
        await update.message.reply_text(f"تمام يا أدمن، حأمسح القديم حق {supplier} وأرفع الجديد...")
        deleted = delete_old_supplier(supplier)
        try:
            rows_to_add = []
            for trade, sci, pack, price, company, _, expiry in items:
                rows_to_add.append([trade, sci, pack, price, company, supplier, expiry])
            for k in range(0, len(rows_to_add), 100):
                sheet.append_rows(rows_to_add[k:k+100])
            await update.message.reply_text(f"تم ✅ مسحت {deleted} قديم، ورفعت {len(rows_to_add)} صنف من {supplier}.")
        except Exception as e:
            await update.message.reply_text(f"ما قدرت أرفع: {e}")
        pending_data.pop(update.effective_user.id, None)
        return
    if query in ["لا", "no"]:
        pending_data.pop(update.effective_user.id, None)
        await update.message.reply_text("تمام، لغيت الرفع.")
        return
    drug_query = query; supplier_filter = ""
    if "@" in query:
        parts = query.split("@", 1)
        drug_query = parts[0].strip(); supplier_filter = parts[1].strip()
    try:
        rows = sheet.get_all_values()[1:]
        found = []
        for r in rows:
            if not r: continue
            match_drug = drug_query in r[0].lower() or (len(r)>1 and drug_query in r[1].lower())
            match_sup = True
            if supplier_filter: match_sup = len(r)>5 and supplier_filter in r[5].lower()
            if match_drug and match_sup: found.append(r)
        if not found:
            await update.message.reply_text(f"ما لقيت '{query_raw}' 😔")
            return
        found.sort(key=lambda r: parse_price(r[3] if len(r) > 3 else ""))
        msg = f"نتائج '{drug_query}' - من الأرخص للأغلى 👇\n\n"
        for r in found[:20]:
            trade = r[0] if len(r)>0 else ""; sci = r[1] if len(r)>1 else ""; pack = r[2] if len(r)>2 else ""
            price = r[3] if len(r)>3 else ""; company = r[4] if len(r)>4 else ""; supplier = r[5] if len(r)>5 else ""; expiry = r[6] if len(r)>6 else ""
            msg += f"💊 {trade}\n🧪 العلمي: {sci}\n📦 العبوة: {pack}\n💰 {price} ج\n🏭 {company} | 🏪 {supplier}\n"
            if expiry: msg += f"📅 {expiry}\n"
            msg += "---\n"
        await update.message.reply_text(msg)
    except Exception as e:
        await update.message.reply_text(f"حصل خطأ: {e}")

async def handle_pdf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("عذراً، رفع الملفات للأدمن بس 🙏")
        return
    doc = update.message.document
    if not doc or not doc.file_name.lower().endswith('.pdf'):
        await update.message.reply_text("ارسل ملف PDF بس 🙏")
        return
    supplier = doc.file_name.replace('.pdf','').replace('.PDF','').strip()
    supplier = re.sub(r'^\(\d+\)\s*\d+_', '', supplier).strip()
    await update.message.reply_text(f"وصلني ملف {supplier}، بقرا فيهو بـ 3 عقول... ⚡\nالملفات الكبيرة ممكن تاخد دقيقة.")
    try:
        f = await doc.get_file(); buf = io.BytesIO(); await f.download_to_memory(buf); buf.seek(0)
        all_text = ""
        with pdfplumber.open(buf) as pdf:
            for page in pdf.pages:
                t = page.extract_text() or ""
                all_text += t + "\n"
        print(f"PDF text len: {len(all_text)}")
        if not all_text.strip():
            await update.message.reply_text("الملف ده كلو صور، ما فيهو نص 😔\nجرب ملف فيهو نص.")
            return
        items = clean_with_ai(all_text, supplier)
        if not items:
            await update.message.reply_text("الـ 3 عقول ما قدرو يقرا الملف 😔\nافتح Render -> Logs وصور لي سطر `OpenRouter error`")
            return
        pending_data[update.effective_user.id] = {"items": items, "supplier": supplier}
        preview = "\n".join([f"💊 {t} | 🧪 {s} | 📦 {p} | 💰 {pr} | 🏭 {c}" for t,s,p,pr,c,_,_ in items[:15]])
        await update.message.reply_text(f"قرا {len(items)} صنف من {supplier}.\n\nأول 15 بعد التنظيف:\n{preview}\n\nلو كويسة اكتب `نعم` عشان أرفع.\nلو ما كويسة اكتب `لا`.")
    except Exception as e:
        await update.message.reply_text(f"ما قدرت أقرا الملف: {e}")

async def photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("وصلتني الصورة ✅")

if __name__ == "__main__":
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.PHOTO, photo))
    app.add_handler(MessageHandler(filters.Document.PDF, handle_pdf))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    app.run_polling()
