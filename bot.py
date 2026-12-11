import os, json, logging, re, io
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
    if not text:
        return text
    if any('\u0600' <= c <= '\u06FF' for c in text):
        try:
            return get_display(arabic_reshaper.reshape(text))
        except:
            return text
    return text

# كلمات ما تعتبر شركة أبداً
IGNORED_COMPANY = ["قائمة", "اسعار", "الاسعار", "price", "list", "السودان", "قائمة للاسعار", "للاسعار", "total", "المجموع", "page", "صفحة"]

def is_company_line(line):
    low = line.lower().strip()
    for w in IGNORED_COMPANY:
        if w in low:
            return False
    if not any(ch.isdigit() for ch in line) and 2 < len(line) < 40 and len(line.split()) <= 3:
        if not re.match(r'^([A-Z]\s+)+[A-Z]$', line):
            return True
    return False

def parse_pdf_generic(text_all):
    results = []
    blocks = re.split(r'\n\s*\n', text_all)
    if len(blocks) < 3:
        blocks = [text_all]
    for block in blocks:
        lines = [l.strip() for l in block.split("\n") if l.strip()]
        if not lines:
            continue
        current_company = ""
        # أول سطر لو شركة
        if lines and is_company_line(lines[0]):
            current_company = fix_arabic(lines[0])
            lines = lines[1:]
        for line in lines:
            if re.match(r'^\d+\s*/\s*\d+$', line): continue
            if "page" in line.lower() and len(line) < 20: continue
            if line.lower().startswith("total"): continue
            # تجاهل ترويسة قائمة الاسعار
            low = line.lower()
            if "قائمة" in low or "قائمة للاسعار" in low or "price list" in low:
                continue
            if is_company_line(line):
                current_company = fix_arabic(line)
                continue
            date_m = re.search(r'(\d{4}/\d{2}/\d{2})', line)
            expiry = date_m.group(1) if date_m else ""
            line2 = re.sub(r'\d{4}/\d{2}/\d{2}', '', line).strip()
            price_m = re.findall(r'\d[\d,]*\.\d{2}|\d[\d,]+', line2)
            if not price_m:
                continue
            price = price_m[-1].replace(',', '').split('.')[0]
            rest = re.sub(r'^\d+\s*', '', line2)
            rest = rest.replace(price_m[-1], '').strip()
            if len(rest) < 3 or not price.isdigit():
                continue
            trade = rest; scientific = ""; pack = ""
            if "/" in rest:
                parts = rest.split("/", 1)
                trade = parts[0].strip()
                after = parts[1].strip()
                m = re.match(r'(\d+\s*\w+)\s+(.*)', after)
                if m:
                    pack = m.group(1)
                    sci = m.group(2).strip()
                    unit_m = re.search(r'(box|bottle|vial|syringe|tube|amp|gel)\s*$', sci, re.I)
                    if unit_m:
                        pack = f"{pack} - {unit_m.group(1)}"
                        sci = re.sub(r'(box|bottle|vial|syringe|tube|amp|gel)\s*$', '', sci, flags=re.I).strip()
                    scientific = sci
                else:
                    pack = after
            else:
                words = rest.split()
                if len(words) > 2:
                    trade = " ".join(words[:2])
                    scientific = " ".join(words[2:])
            results.append([fix_arabic(trade), fix_arabic(scientific), fix_arabic(pack), price, current_company, "", expiry])
    return results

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
        await update.message.reply_text(f"أهلاً يا أدمن 👑\nID بتاعك: {update.effective_user.id}\n\nانت بس البتقدر ترفع PDF.\n\nللتفتيش: اكتب اسم الدواء\nلمورد واحد: بنادول @ الوالي\nللرفع: ارسل PDF هنا.")
    else:
        await update.message.reply_text("أهلاً بيك في بوت مقارنة أسعار الأدوية 💊\n\nاكتب اسم الدواء (تجاري أو علمي).\n\nمثال: بنادول\nمثال لمورد واحد: بنادول @ الوالي")

async def search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query_raw = update.message.text.strip()
    query = query_raw.lower()
    if query.startswith("/"):
        return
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
                if not company or "قائمة" in company:
                    company = supplier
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
        drug_query = parts[0].strip()
        supplier_filter = parts[1].strip()
    elif " من " in query:
        parts = query.split(" من ", 1)
        drug_query = parts[0].strip()
        supplier_filter = parts[1].strip()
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
        msg = f"نتائج '{drug_query}' - من الأرخص للأغلى 👇\n\n" if not supplier_filter else f"نتائج '{drug_query}' من {supplier_filter} 👇\n\n"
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
        await update.message.reply_text("عذراً، رفع الملفات للأدمن بس 🙏\nانت تقدر تفتش بس، اكتب اسم الدواء.")
        return
    doc = update.message.document
    if not doc or not doc.file_name.lower().endswith('.pdf'):
        await update.message.reply_text("ارسل ملف PDF بس 🙏")
        return
    supplier = fix_arabic(doc.file_name.replace('.pdf','').replace('.PDF','').strip())
    supplier = re.sub(r'^\(\d+\)\s*\d+_', '', supplier).strip()
    await update.message.reply_text(f"وصلني ملف {supplier}، بقرا فيهو... ⏳")
    try:
        f = await doc.get_file(); buf = io.BytesIO(); await f.download_to_memory(buf); buf.seek(0)
        all_text = ""
        with pdfplumber.open(buf) as pdf:
            for page in pdf.pages:
                t = page.extract_text() or ""
                all_text += fix_arabic(t) + "\n"
        items = parse_pdf_generic(all_text)
        if not items:
            await update.message.reply_text("ما لقيت أسعار واضحة 😔")
            return
        pending_data[update.effective_user.id] = {"items": items, "supplier": supplier}
        preview = "\n".join([f"{t} | {s} | {p} | {pr} | {c}" for t,s,p,pr,c,_,_ in items[:10]])
        await update.message.reply_text(f"لقيت {len(items)} صنف من {supplier}.\n\nأول 10:\n{preview}\n\nلو رفعتو، حأمسح القديم حق {supplier} وأرفع الجديد.\nلو صح اكتب `نعم` عشان أرفع.")
    except Exception as e:
        await update.message.reply_text(f"ما قدرت أقرا الملف: {e}")

async def photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("وصلتني الصورة ✅\nلسه بنطور قراءة الصور.")

if __name__ == "__main__":
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.PHOTO, photo))
    app.add_handler(MessageHandler(filters.Document.PDF, handle_pdf))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    app.run_polling()
