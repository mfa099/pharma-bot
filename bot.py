import os, json, logging, re, io
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters
from google.oauth2.service_account import Credentials
import gspread
import pdfplumber

logging.basicConfig(level=logging.INFO)
TOKEN = os.getenv("BOT_TOKEN")
SHEET_ID = os.getenv("SHEET_ID")
GOOGLE_JSON = os.getenv("GOOGLE_CREDENTIALS_JSON")

creds = Credentials.from_service_account_info(json.loads(GOOGLE_JSON), scopes=["https://www.googleapis.com/auth/spreadsheets"])
client = gspread.authorize(creds)
sheet = client.open_by_key(SHEET_ID).sheet1

pending_data = {}

def parse_price(s):
    nums = re.findall(r'\d+', str(s).replace(',', ''))
    return int(nums[0]) if nums else 999999999

def parse_pdf_generic(text_all):
    lines = [l.strip() for l in text_all.split("\n") if l.strip()]
    results = []
    current_company = ""
    for line in lines:
        if not any(ch.isdigit() for ch in line) and len(line) < 30:
            current_company = line
            continue
        date_m = re.search(r'(\d{4}/\d{2}/\d{2})', line)
        expiry = date_m.group(1) if date_m else ""
        line_no_date = re.sub(r'\d{4}/\d{2}/\d{2}', '', line).strip()
        price_m = re.findall(r'\d[\d,]*\.\d{2}|\d[\d,]+', line_no_date)
        if not price_m:
            continue
        price = price_m[-1].replace(',', '').split('.')[0]
        name = re.sub(r'^\d+\s*', '', line_no_date)
        name = name.replace(price_m[-1], '').strip()
        if len(name) > 3 and price.isdigit() and int(price) > 0:
            results.append([name, price, current_company, "", expiry])
    return results

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("أهلاً بيك في بوت مقارنة أسعار الأدوية 💊\n\nاكتب اسم الدواء، وحأجيب ليك كل الأسعار من كل الموردين مرتبة من الأرخص للأغلى.\n\nمثال: بنادول\n\nعشان ترفع برايس جديد: ارسل ملف PDF هنا.")

async def search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.message.text.strip().lower()
    if query.startswith("/"):
        return
    if query in ["نعم", "yes", "ايوا", "ايوه", "نعم ارفع"]:
        data = pending_data.get(update.effective_user.id)
        if not data:
            await update.message.reply_text("ما في ملف معلق، ارسل PDF أول.")
            return
        items = data["items"]
        supplier = data["supplier"]
        await update.message.reply_text(f"تمام، حأرفع {len(items)} صنف من {supplier}...")
        try:
            rows_to_add = []
            for name, price, company, _, expiry in items:
                rows_to_add.append([name, price, company, supplier, expiry])
            for k in range(0, len(rows_to_add), 100):
                sheet.append_rows(rows_to_add[k:k+100])
            await update.message.reply_text(f"تم ✅ رفعت {len(rows_to_add)} صنف من {supplier} في الشيت.\nجرب افتش باسم دواء هسي.")
        except Exception as e:
            await update.message.reply_text(f"ما قدرت أرفع: {e}")
        pending_data.pop(update.effective_user.id, None)
        return
    if query in ["لا", "no"]:
        pending_data.pop(update.effective_user.id, None)
        await update.message.reply_text("تمام، لغيت الرفع.")
        return
    try:
        rows = sheet.get_all_values()[1:]
        found = [r for r in rows if r and query in r[0].lower()]
        if not found:
            await update.message.reply_text(f"ما لقيت '{query}' في الشيت 😔\nجرب اسم تاني أو جزء من الاسم.")
            return
        found.sort(key=lambda r: parse_price(r[1] if len(r) > 1 else ""))
        msg = f"نتائج '{query}' - مرتبة من الأرخص للأغلى 👇\n\n"
        for r in found[:20]:
            name = r[0] if len(r) > 0 else ""
            price = r[1] if len(r) > 1 else ""
            company = r[2] if len(r) > 2 else ""
            supplier = r[3] if len(r) > 3 else ""
            expiry = r[4] if len(r) > 4 else ""
            msg += f"💊 {name}\n💰 {price} ج\n🏭 الشركة: {company}\n🏪 المورد: {supplier}\n"
            if expiry:
                msg += f"📅 صلاحية: {expiry}\n"
            msg += "---\n"
        await update.message.reply_text(msg)
    except Exception as e:
        await update.message.reply_text(f"حصل خطأ، حاول تاني: {e}")

async def handle_pdf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if not doc or not doc.file_name.lower().endswith('.pdf'):
        await update.message.reply_text("ارسل ملف PDF بس 🙏")
        return
    supplier = doc.file_name.replace('.pdf', '').replace('.PDF', '').strip()
    await update.message.reply_text(f"وصلني ملف {supplier}، بقرا فيهو... ⏳")
    try:
        f = await doc.get_file()
        buf = io.BytesIO()
        await f.download_to_memory(buf)
        buf.seek(0)
        all_text = ""
        with pdfplumber.open(buf) as pdf:
            for page in pdf.pages:
                all_text += (page.extract_text() or "") + "\n"
        if not all_text.strip():
            await update.message.reply_text("ما قدرت أقرا نص من الـ PDF ده 😔\nممكن يكون صور.")
            return
        items = parse_pdf_generic(all_text)
        if not items:
            await update.message.reply_text("قرايت الملف لكن ما لقيت أسعار واضحة 😔")
            return
        pending_data[update.effective_user.id] = {"items": items, "supplier": supplier}
        preview = "\n".join([f"{n} - {p}" for n, p, c, _, _ in items[:15]])
        await update.message.reply_text(f"لقيت {len(items)} صنف من {supplier}.\n\nأول 15 صنف:\n\n{preview}\n\nلو صح، اكتب `نعم` عشان أرفعهم كلهم.")
    except Exception as e:
        await update.message.reply_text(f"ما قدرت أقرا الملف: {e}")

async def photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("وصلتني الصورة ✅\nلسه بنطور قراءة الصور، حتشتغل في الخطوة الجاية.")

if __name__ == "__main__":
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.PHOTO, photo))
    app.add_handler(MessageHandler(filters.Document.PDF, handle_pdf))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    app.run_polling()
