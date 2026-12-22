"""PDF invoices on the supplied BLR letterhead."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

import fitz
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph, Table, TableStyle
from reportlab.pdfgen import canvas

LETTERHEAD = Path(__file__).resolve().parent.parent / 'assets' / 'blr-letterhead.pdf'
# Payment details transcribed from BLR Enterprises' cancelled cheque.
BANK_DETAILS = {
    'account_name': 'BLR ENTERPRISES',
    'bank': 'Kotak Mahindra Bank',
    'account_number': '9008064643',
    'ifsc': 'KKBK0009807',
    'account_type': 'Current Account',
    'branch': 'Sands Gateway, Sarjapura Main Road, Bangalore - 562125',
}


def invoice_amounts(value, others_value=""):
    text = str(value or '').replace(',', '').replace('₹', '').strip()
    try:
        freight = Decimal(text)
    except InvalidOperation:
        raise ValueError('Enter a valid freight amount before generating an invoice.')
    if not freight.is_finite() or freight <= 0:
        raise ValueError('Freight amount must be greater than zero to generate an invoice.')
    freight = freight.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    others_text = str(others_value or '').replace(',', '').replace('₹', '').strip()
    try:
        others = Decimal(others_text) if others_text else Decimal('0')
    except InvalidOperation:
        raise ValueError('Others amount must be a valid number.')
    if not others.is_finite() or others < 0:
        raise ValueError('Others amount must be zero or greater.')
    others = others.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    taxable = freight + others
    gst = (taxable * Decimal('0.18')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    return freight, others, taxable, gst, taxable + gst


def build_invoice(record, bill_to, invoice_date):
    if bill_to not in ('consignor', 'consignee'):
        raise ValueError('Choose consignor or consignee for billing.')
    freight, others, taxable, gst, total = invoice_amounts(record.get('freight_amount'), record.get('others_amount'))
    recipient = str(record.get(bill_to) or '').strip()
    if not recipient:
        raise ValueError(f'Add the {bill_to} name to this LR before generating its invoice.')
    lr = str(record['lr_number'])
    background = fitz.open(LETTERHEAD)
    width, height = background[0].rect.width, background[0].rect.height
    stream = BytesIO()
    pdf = canvas.Canvas(stream, pagesize=(width, height))
    pdf.setTitle(f'Invoice - {lr}')
    navy = colors.HexColor('#14264b')
    muted = colors.HexColor('#64748b')
    style = ParagraphStyle('invoice', fontName='Helvetica', fontSize=10, leading=14, textColor=navy)
    small = ParagraphStyle('small', parent=style, fontSize=9, leading=12)
    def text(value, sty=style):
        return Paragraph(escape(str(value or '-')), sty)
    def table(rows, top, widths, header=False, bottom_limit=560):
        item = Table(rows, colWidths=widths, hAlign='LEFT')
        rules = [('VALIGN',(0,0),(-1,-1),'TOP'), ('LEFTPADDING',(0,0),(-1,-1),10), ('RIGHTPADDING',(0,0),(-1,-1),10), ('TOPPADDING',(0,0),(-1,-1),8), ('BOTTOMPADDING',(0,0),(-1,-1),8), ('BACKGROUND',(0,0),(-1,-1),colors.white), ('LINEBELOW',(0,0),(-1,-1),.4,colors.HexColor('#e2e8f0'))]
        if header:
            rules += [('BACKGROUND',(0,0),(-1,0),colors.HexColor('#eef2f7'))]
        item.setStyle(TableStyle(rules))
        _, h = item.wrap(width-64, height)
        if top + h > bottom_limit:
            raise ValueError('Invoice details are too long for the letterhead. Shorten the party or shipment details.')
        item.drawOn(pdf,32,height-top-h)
        return top+h
    pdf.setFillColor(navy); pdf.setFont('Helvetica-Bold',22); pdf.drawString(32,height-149,'INVOICE')
    pdf.setFont('Helvetica',9); pdf.setFillColor(muted)
    pdf.drawRightString(width-32,height-140,f'Invoice: INV-{lr}')
    pdf.drawRightString(width-32,height-156,f'Date: {invoice_date}')
    top=table([[text(f'BILL TO ({bill_to.upper()})',small),text('SHIPMENT REFERENCE',small)], [text(recipient),text(f'LR: {lr}\nLR Date: {record.get("lr_date") or "-"}')]],174,[270,width-334])
    top=table([[text('Origin: '+str(record.get('origin') or '-'),small),text('Destination: '+str(record.get('destination') or '-'),small)], [text('Vehicle: '+str(record.get('vehicle_no') or '-'),small),text('Goods: '+str(record.get('material_goods') or '-'),small)]],top+8,[270,width-334])
    top=table([[text('DESCRIPTION',small),text('AMOUNT (INR)',small)], [text('Freight charges'),text(f'{freight:,.2f}')], [text('Others'),text(f'{others:,.2f}')], [text('TAXABLE AMOUNT'),text(f'{taxable:,.2f}')], [text('GST @ 18%'),text(f'{gst:,.2f}')], [text('TOTAL PAYABLE'),text(f'{total:,.2f}')]],top+16,[370,width-434],True)
    pdf.setFillColor(muted);pdf.setFont('Helvetica',8)
    pdf.drawString(42,height-top-20,'Currency: INR | Total = (Freight + Others) + GST at 18%.')
    top=table([
        [text('BANK DETAILS FOR PAYMENT',small),text(BANK_DETAILS['bank'],small)],
        [text('Account name: '+BANK_DETAILS['account_name'],small),text('Account number: '+BANK_DETAILS['account_number'],small)],
        [text('IFSC: '+BANK_DETAILS['ifsc'],small),text('Account type: '+BANK_DETAILS['account_type'],small)],
        [text('Branch',small),text(BANK_DETAILS['branch'],small)],
    ],top+32,[270,width-334],True,bottom_limit=710)
    pdf.setFillColor(navy);pdf.setFont('Helvetica-Bold',9)
    pdf.drawRightString(width-42,height-top-24,'For BLR Enterprises')
    pdf.save()
    overlay = fitz.open(stream=stream.getvalue(),filetype='pdf')
    background[0].show_pdf_page(background[0].rect,overlay,0)
    result = background.tobytes(garbage=4,deflate=True)
    overlay.close();background.close()
    return result
