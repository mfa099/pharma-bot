import os, json, logging, re, io, urllib.request
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters
from google.oauth2.service_account import Credentials
import gspread
import pdfplumber
import arabic_reshaper
from bidi.algorithm import get_display

logging.basicConfig(level=logging.INFO)
TOKEN = os.getenv("BOT_TOKEN")
SHEET_ID = os.getenv("SHEET_ID")
GOOGLE_JSON = os.getenv("GOOGLE_CREDENTIALS_JSON")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "")

creds = Credentials.from_service_account_info(json.loads(GOOGLE_JSON), scopes=["https://www.googleapis.com/auth/spreadsheets"])
client = gspread.authorize(creds)
sheet = client.open_by_key(SHEET_ID).sheet1
pending_data = {}

def is_admin(user_id):
    return user_id == ADMIN_ID

def parse_price(s):
    nums = re.findall(r'\d+', str(s).replace(',', ''))
    return int(nums[0]) if nums else 999999999

def fix_arabic(text):
    if not text: return text
    if any('\u0600' <= c <= '\u06FF' for c in text):
        try: return get_display(arabic_reshaper.reshape(text))
        except: return text
    return text

# ===== الذكاء الاصطناعي - تنظيف بالـ Gemini =====
def clean_with_ai(raw_text, supplier):
    if not GEMINI_KEY:
        return None
    prompt = f"""انت خبير قراءة قوائم أسعار أدوية في السودان.
النص التالي مستخرج من PDF وقد يكون مقلوب أو ملخبط في العربي.
المورد: {supplier}

المطلوب: استخرج كل دواء في سطر واحد بهذا الشكل بالظبط، بدون أي كلام إضافي:
الاسم التجاري | الاسم العلمي | العبوة | السعر | الشركة | تاريخ الانتهاء

قواعد:
- أصلح العربي المقلوب واكتبه مقروء وصحيح
- السعر رقم فقط بدون فواصل
- لو ما في تاريخ انتهاء اكتب فارغ
- لا تضف أي شرح، فقط الأسطر
- لو السطر ما دواء، تجاهله

النص:
{raw_text[:12000]}
"""
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={GEMINI_KEY}"
        data = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode()
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            res = json.loads(resp.read().decode())
            text = res["candidates"][0]["content"]["parts"][0]["text"]
            items = []
            for line in text.split("\n"):
                line = line.strip().replace("*","")
                if "|" not in line: continue
                parts = [p.strip() for p in line.split("|")]
                if len(parts) < 4: continue
                while len(parts) < 6: parts.append("")
                trade, sci, pack, price, company, expiry = parts[:6]
                price = re.sub(r'[^0-9]', '', price)
                if not trade or not price: continue
                items.append([trade, sci, pack, price, company or supplier, supplier, expiry])
            return items
    except Exception as e:
        print(f"AI error: {e}")
        return None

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
        await update.message.reply_text(f"أهلاً يا أدمن 👑\nID بتاعك: {update.effective_user.id}\n\nانت بس البتقدر ترفع PDF.\n\nالبوت هسي مربوط بالذكاء الاصطناعي 🧠\nارسل PDF وحأقراهو وأنظمو ليك، وانت توافق قبل الرفع.\n\nللتفتيش: اكتب اسم الدواء")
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
    drug_query = query
    supplier_filter = ""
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
            if supplier_filter:
                match_sup = len(r)>5 and supplier_filter in r[5].lower()
            if match_drug and match_sup:
                found.append(r)
        if not found:
            await update.message.reply_text(f"ما لقيت '{query_raw}' 😔")
            return
        found.sort(key=lambda r: parse_price(r[3] if len(r) > 3 else ""))
        msg = f"نتائج '{drug_query}' - من الأرخص للأغلى 👇\n\n"
        for r in found[:20]:
            trade = r[0] if len(r)>0 else ""
            sci = r[1] if len(r)>1 else ""
            pack = r[2] if len(r)>2 else ""
            price = r[3] if len(r)>3 else ""
            company = r[4] if len(r)>4 else ""
            supplier = r[5] if len(r)>5 else ""
            expiry = r[6] if len(r)>6 else ""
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
    await update.message.reply_text(f"وصلني ملف {supplier}، بقرا فيهو بالذكاء الاصطناعي... 🧠⏳\nده ممكن ياخد 20-30 ثانية.")
    try:
        f = await doc.get_file(); buf = io.BytesIO(); await f.download_to_memory(buf); buf.seek(0)
        all_text = ""
        with pdfplumber.open(buf) as pdf:
            for page in pdf.pages:
                t = page.extract_text() or ""
                all_text += t + "\n"
        items = clean_with_ai(all_text, supplier)
        if not items:
            await update.message.reply_text("الذكاء الاصطناعي ما قدر يقرا الملف 😔 جرب ملف تاني أو أصغر.")
            return
        pending_data[update.effective_user.id] = {"items": items, "supplier": supplier}
        preview = "\n".join([f"💊 {t} | 🧪 {s} | 📦 {p} | 💰 {pr} | 🏭 {c}" for t,s,p,pr,c,_,_ in items[:15]])
        await update.message.reply_text(f"الذكاء الاصطناعي قرا {len(items)} صنف من {supplier}.\n\nأول 15 بعد التنظيف:\n{preview}\n\nدي الرسالة الجاتني من الذكاء الاصطناعي، هل هي كويسة؟\nلو كويسة اكتب `نعم` عشان أرفع.\nلو ما كويسة اكتب `لا`.")
    except Exception as e:
        await update.message.reply_text(f"ما قدرت أقرا الملف: {e}")

async def photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("وصلتني الصورة ✅\nلسه بنطور قراءة الصور بالذكاء الاصطناعي.")

if __name__ == "__main__":
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.PHOTO, photo))
    app.add_handler(MessageHandler(filters.Document.PDF, handle_pdf))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    app.run_polling()
