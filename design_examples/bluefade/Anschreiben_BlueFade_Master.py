"""Personenfreie Fassung des originalen BlueFade-Anschreiben-Masters.
Geometrie, Verlauf und Typografie des Originals beibehalten.
"""
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.lib.colors import Color
from reportlab.lib.utils import ImageReader
import json, os, sys

W, H = A4
TEXT = Color(0.082353, 0.105882, 0.125490)
MUTED = Color(0.337255, 0.384314, 0.415686)
X_MAIN = 182.0
X_RIGHT = 567.2756
BODY_SIZE = 8.95
BODY_LEADING = 11.55
PARA_GAP = 6.0
BODY_WIDTH = X_RIGHT - X_MAIN
BODY_WRAP_WIDTH = 382.0

CLOSING_TOP_GAP = 13.5
SIGNATURE_W = 80.0
SIGNATURE_H = 33.8

# Locked design contract extracted from dem originalen BlueFade-Master (personenfreie Fassung).
# Core fonts and exact master geometry are intentionally fixed.

def _gradient(c):
    steps = 120
    for i in range(steps):
        t = i / (steps - 1)
        r = 0.76 + (0.98 - 0.76) * t
        g = 0.91 + (0.99 - 0.91) * t
        b = 0.98 + (1.00 - 0.98) * t
        c.setFillColor(Color(r, g, b))
        c.rect(i * 1.25, 0, 2.25, H, fill=1, stroke=0)

def _font(c, bold=False, size=BODY_SIZE, color=TEXT):
    c.setFillColor(color)
    c.setFont('Helvetica-Bold' if bold else 'Helvetica', size)

def _width(text, bold=False, size=BODY_SIZE):
    return pdfmetrics.stringWidth(text, 'Helvetica-Bold' if bold else 'Helvetica', size)

def _wrap(text, max_width=BODY_WIDTH, size=BODY_SIZE, bold=False, max_lines=None):
    words = text.split()
    if not words:
        return ['']
    lines, cur = [], ''
    for word in words:
        test = word if not cur else cur + ' ' + word
        if _width(test, bold, size) <= max_width:
            cur = test
        else:
            if not cur:
                raise ValueError(f'Single token too wide at {size} pt: {word}')
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    if max_lines is not None and len(lines) > max_lines:
        raise ValueError(f'Text requires {len(lines)} lines; max {max_lines}: {text}')
    return lines

def _draw_lines(c, lines, x, y, size, leading, bold=False, color=TEXT):
    _font(c, bold, size, color)
    for i, line in enumerate(lines):
        c.drawString(x, y - i * leading, line)

def render_cover(data, output_path):
    required = ['name','contact_line','recipient_lines','date','subject','greeting','paragraphs','closing']
    missing = [k for k in required if k not in data]
    if missing:
        raise ValueError('Missing keys: ' + ', '.join(missing))
    rec = data['recipient_lines']
    if not (1 <= len(rec) <= 4):
        raise ValueError('recipient_lines must contain 1 to 4 lines')
    if not (1 <= len(data['paragraphs']) <= 6):
        raise ValueError('paragraphs must contain 1 to 6 paragraphs')

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    c = canvas.Canvas(output_path, pagesize=A4)
    c.setTitle('untitled'); c.setSubject('unspecified'); c.setAuthor('anonymous'); c.setCreator('anonymous')
    _gradient(c)

    # Header - locked. Only personal content is configurable.
    if _width(data['name'], True, 16.0) > W - 84 or _width(data['contact_line'], False, 8.6) > W - 84:
        raise ValueError('Name or contact line too wide')
    _font(c, True, 16.0, TEXT); c.drawString(42.0, 796.8898, data['name'])
    _font(c, False, 8.6, MUTED)
    c.drawString(42.0, 779.8898, data['contact_line'])

    # Recipient block - 4 fixed rows. First row bold, remaining rows regular.
    rec_y = [729.8898, 714.8898, 699.8898, 684.8898]
    for i, line in enumerate(rec):
        size = 10.0 if i == 0 else 9.2
        bold = (i == 0)
        if _width(line, bold, size) > 250.0:
            raise ValueError(f'Recipient line {i+1} too wide: {line}')
        _font(c, bold, size, TEXT)
        c.drawString(X_MAIN, rec_y[i], line)

    date = data['date']
    if _width(date, False, 9.2) > 150:
        raise ValueError('Date too wide')
    _font(c, False, 9.2, TEXT); c.drawRightString(X_RIGHT, 684.8898, date)

    # Subject - fixed typography, maximum two lines.
    subj_lines = _wrap(data['subject'], BODY_WIDTH, 11.1, True, max_lines=2)
    _draw_lines(c, subj_lines, X_MAIN, 643.8898, 11.1, 14.0, True, TEXT)

    # Body begins at the exact master baseline. It always keeps master font/leading;
    # text is rewritten rather than squeezed when it does not fit.
    _font(c, False, BODY_SIZE, TEXT)
    greeting = data['greeting']
    if _width(greeting, False, BODY_SIZE) > BODY_WIDTH:
        raise ValueError('Greeting too wide')
    c.drawString(X_MAIN, 603.8898, greeting)

    y = 586.3398
    total_body_lines = 0
    for p in data['paragraphs']:
        lines = _wrap(p, BODY_WRAP_WIDTH, BODY_SIZE, False)
        _draw_lines(c, lines, X_MAIN, y, BODY_SIZE, BODY_LEADING, False, TEXT)
        total_body_lines += len(lines)
        y -= BODY_LEADING * len(lines) + PARA_GAP

    # Give the closing its own visual breathing room; it should not look attached
    # to the final paragraph.
    y -= CLOSING_TOP_GAP
    closing = data['closing']
    if _width(closing, False, BODY_SIZE) > BODY_WIDTH:
        raise ValueError('Closing too wide')
    _font(c, False, BODY_SIZE, TEXT); c.drawString(X_MAIN, y, closing)

    # Optional personal signature supplied locally; never commit personal images.
    signature_y = y - 46.0
    if data.get('signature_path'):
        sig = ImageReader(data['signature_path'])
        c.drawImage(sig, X_MAIN - 1.0, signature_y, width=SIGNATURE_W, height=SIGNATURE_H,
                    preserveAspectRatio=True, mask='auto')
    name_y = signature_y - 8.0
    if name_y < 145.0:
        raise ValueError(
            f'Cover letter body is too long for locked master ({total_body_lines} wrapped paragraph lines). '
            'Shorten/rewrite the text; do not shrink the typography.'
        )
    _font(c, True, 9.05, TEXT); c.drawString(X_MAIN, name_y, data['name'])
    c.save()


def main():
    if len(sys.argv) != 3:
        print('Usage: Anschreiben_BlueFade_Master.py data.json output.pdf')
        raise SystemExit(2)
    with open(sys.argv[1], 'r', encoding='utf-8') as f:
        data = json.load(f)
    render_cover(data, sys.argv[2])

if __name__ == '__main__':
    main()
