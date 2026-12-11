import os, json, logging, re
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters
from google.oauth2.service_account import Credentials
import gspread

logging.basicConfig(level=logging.INFO)
TOKEN = os.getenv("BOT_TOKEN")
SHEET_ID = os.getenv("SHEET_ID")
GOOGLE_JSON = os.getenv("GOOGLE_CREDENTIALS_JSON")

creds = Credentials.from_service_account_info(json.loads(GOOGLE_JSON), scopes=["https://www.googleapis.com/auth/spreadsheets"])
client = gspread.authorize(creds)
sheet = client.open_by_key(SHEET_ID).sheet1

def parse_price(s):
    # يشيل أي حروف ويخلي الأرقام بس عشان الترتيب
    nums = re.findall(r'\d+', str(s).replace(',', ''))
    return int(nums[0]) if nums else 999999999

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("أهلاً بيك في بوت مقارنة أسعار الأدوية 💊\n\nاكتب اسم الدواء، وحأجيب ليك كل الأسعار من كل الموردين مرتبة من الأرخص للأغلى.\n\nمثال: بنادول")

async def search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.message.text.strip().lower()
    if query.startswith("/"): return
    try:
        rows = sheet.get_all_values()[1:]
        found = [r for r in rows if r and query in r[0].lower()]
        if not found:
            await update.message.reply_text(f"ما لقيت '{query}' في الشيت 😔\nجرب اسم تاني أو جزء من الاسم.")
            return
        # ترتيب من الأرخص للأغلى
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

async def photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("وصلتني الصورة ✅\nلسه بنطور قراءة الصور، حتشتغل في الخطوة الجاية.")

if __name__ == "__main__":
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.PHOTO, photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    app.run_polling()
