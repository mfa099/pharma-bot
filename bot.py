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

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("أهلاً بيك في بوت مقارنة أسعار الأدوية 💊\n\nاكتب اسم الدواء، وحأجيب ليك كل الأسعار من كل الموردين مرتبة من الأرخص للأغلى.\n\nمثال: بنادول\n\nعشان ترفع برايس جديد: ارسل ملف PDF هنا.")

async def search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.message.text.strip().lower()
    if query.startswith("/"):
        return
    # تأكيد رفع PDF
    if query in ["نعم", "yes", "ايوا", "ايوه"]:
        data = pending_data.get(update.effective_user.id)
        if not data:
            await update.message.reply_text("ما في ملف معلق، ارسل PDF أول.")
            return
        await update.message.reply_text(f"تمام، حأرفع {len(data)} سطر في الشيت...")
        try:
            # نحاول نحول كل سطر لـ [اسم, سعر, شركة, مورد, تاريخ]
            rows_to_add = []
            for line in data:
                # نطلع السعر من السطر: آخر رقم كبير
                nums = re.findall(r'\d[\d,]*', line)
                price = nums[-1] if nums else ""
                name = line
                # نشيل السعر من الاسم
                if price:
                    name = line.replace(price, "").strip()
                rows_to_add.append([name, price, "", "من PDF", "2026-12-11"])
            sheet.append_rows(rows_to_add)
            await update.message.reply_text(f"تم ✅ رفعت {len(rows_to_add)} صنف في الشيت.\nجرب افتش باسم دواء هسي.")
        except Exception as e:
            await update.message.reply_text(f"ما قدرت أرفع: {e}")
        pending_data.pop(update.effective_user.id, None)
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
            msg += f"💊 {name}\n💰 {price} ج\n🏭 الشركة: {company}\n🏪 المورد: {supplier}\n---\n"
        await update.message.reply_text(msg)
    except Exception as e:
        await update.message.reply_text(f"حصل خطأ، حاول تاني: {e}")

async def handle_pdf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if not doc or not doc.file_name.lower().endswith('.pdf'):
        await update.message.reply_text("ارسل ملف PDF بس 🙏")
        return
    await update.message.reply_text("وصلني الـ PDF، بقرا فيهو... ⏳")
    try:
        f = await doc.get_file()
        buf = io.BytesIO()
        await f.download_to_memory(buf)
        buf.seek(0)
        extracted = []
        with pdfplumber.open(buf) as pdf:
            for page in pdf.pages:
                text = page.extract_text() or ""
                for line in text.split("\n"):
                    line = line.strip()
                    if line and any(ch.isdigit() for ch in line) and len(line) > 3:
                        extracted.append(line)
        if not extracted:
            await update.message.reply_text("ما قدرت أقرا نص من الـ PDF ده 😔\nممكن يكون صور، حنجرب قراءة الصور بعدين.")
            return
        pending_data[update.effective_user.id] = extracted
        preview = "\n".join(extracted[:20])
        await update.message.reply_text(f"لقيت {len(extracted)} سطر في الملف.\n\nأول 20 سطر:\n\n{preview}\n\nلو القراية صح، اكتب `نعم` عشان أرفعهم في الشيت.")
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
