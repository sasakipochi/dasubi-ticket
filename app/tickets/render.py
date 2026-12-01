"""QR 画像と印刷用 PDF をその場で作る (ファイルとして保存しない)。"""
import io

import qrcode
import qrcode.image.svg
from django.utils import timezone
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

QR_PREFIX = "DSB1:"

pdfmetrics.registerFont(UnicodeCIDFont("HeiseiKakuGo-W5"))
FONT = "HeiseiKakuGo-W5"


def qr_payload(ticket):
    return QR_PREFIX + ticket.qr_token


def parse_qr(text):
    text = (text or "").strip()
    if text.startswith(QR_PREFIX):
        return text[len(QR_PREFIX):]
    return None


def _qr(ticket):
    q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
    q.add_data(qr_payload(ticket))
    q.make(fit=True)
    return q


def qr_png(ticket, box_size=10):
    q = _qr(ticket)
    q.box_size = box_size
    img = q.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def qr_svg(ticket):
    q = _qr(ticket)
    img = q.make_image(image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode()


def local(dt):
    return timezone.localtime(dt)


def date_label(dt):
    d = local(dt)
    wd = "月火水木金土日"[d.weekday()]
    return f"{d.year}年{d.month}月{d.day}日（{wd}）"


def time_label(dt):
    d = local(dt)
    return f"{d.hour}:{d.minute:02d}"


def tickets_pdf(tickets, contact_email=""):
    """A4 に1席ずつ。そのまま印刷して受付で見せるか、招待客に手渡せる体裁。"""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    w, h = A4
    for t in tickets:
        perf = t.order.performance
        top = h - 25 * mm
        c.setFillColorRGB(0.55, 0.07, 0.12)
        c.rect(0, h - 12 * mm, w, 12 * mm, stroke=0, fill=1)
        c.setFillColorRGB(1, 1, 1)
        c.setFont(FONT, 11)
        c.drawString(20 * mm, h - 8 * mm, "入場券（このページを受付でお見せください）")
        c.setFillColorRGB(0, 0, 0)
        c.setFont(FONT, 20)
        c.drawString(20 * mm, top - 8 * mm, perf.title)
        c.setFont(FONT, 13)
        y = top - 20 * mm
        for line in [
            f"日時　{date_label(perf.starts_at)}　{time_label(perf.starts_at)} 開演（{time_label(perf.doors_at)} 開場）",
            f"会場　{perf.venue}",
        ]:
            c.drawString(20 * mm, y, line)
            y -= 8 * mm
        c.setFont(FONT, 28)
        c.drawString(20 * mm, y - 10 * mm, t.seat.label)
        img = ImageReader(io.BytesIO(qr_png(t, box_size=12)))
        size = 80 * mm
        c.drawImage(img, (w - size) / 2, y - 25 * mm - size, size, size)
        yy = y - 32 * mm - size
        c.setFont(FONT, 14)
        c.drawCentredString(w / 2, yy, f"受付用番号　{t.manual_code}")
        yy -= 12 * mm
        if t.recipient_email:
            c.setFont(FONT, 13)
            name = f"{t.recipient_name} 様" if t.recipient_name else t.recipient_email
            c.drawCentredString(w / 2, yy, f"{name}（{t.order.buyer_name} 様よりご招待）")
            yy -= 10 * mm
        c.setFont(FONT, 10)
        notes = [
            "・この QR コードは1回だけ有効です。最初に受付をした方のみ入場できます。",
            "・QR コードが読めないときは、受付で「受付用番号」をお伝えください。",
            f"・お問い合わせ: {contact_email or perf.contact_email}",
        ]
        for n in notes:
            c.drawString(20 * mm, yy, n)
            yy -= 6 * mm
        c.showPage()
    c.save()
    return buf.getvalue()
