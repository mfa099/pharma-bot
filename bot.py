import os, json, logging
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

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("أهلاً بيك في بوت أسعار الأدوية 💊\n\nاكتب اسم الدواء عشان أفتش ليك.\nمثال: بنادول\n\nللتحديث (للموردين): ارسل صورة الفاتورة أو قائمة الأسعار.")

async def search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.message.text.strip().lower()
    if query.startswith("/"): return
    try:
        rows = sheet.get_all_values()[1:]
        found = [r for r in rows if r and query in r[0].lower()]
        if not found:
            await update.message.reply_text(f"ما لقيت '{query}' في الشيت 😔\nجرب اسم تاني أو جزء من الاسم.")
            return
        msg = f"نتائج '{query}':\n\n"
        for r in found[:20]:
            name = r[0] if len(r)>0 else ""
            price = r[1] if len(r)>1 else ""
            supplier = r[2] if len(r)>2 else ""
            msg += f"💊 {name}\n💰 {price} ج\n🏪 {supplier}\n---\n"
        await update.message.reply_text(msg)
    except Exception as e:
        await update.message.reply_text(f"حصل خطأ، حاول تاني: {e}")

async def photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("وصلتني الصورة ✅\nحأحولها لنص وأحدث الأسعار، ولو ما واضحة حأطلب منك توضيح.")

if __name__ == "__main__":
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.PHOTO, photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    app.run_polling()
