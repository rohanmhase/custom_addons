#!/usr/bin/env python3
# Move the Show/Hide Activity Log toggle INTO the sheet (top-left, grey button),
# like the EMI reference. On wide screens Odoo lays forms out as a nowrap flex row,
# so anything sitting next to o_form_sheet_bg squeezes the sheet into a right strip.
# Also hardens the log wrapper's class (keeps the log in place, hidden by default).
# Idempotent. Run from the module root:  python3 patch_toggle_v3.py
import re, pathlib

FILES = [
    "views/rent_agreement_views.xml",
    "views/rent_owner_views.xml",
    "views/rent_license_views.xml",
]

TOGGLE_BLOCK = (
    '                    <div class="mb-2">\n'
    '                        <field name="show_chatter" invisible="1"/>\n'
    '                        <button name="action_toggle_chatter" type="object" class="btn-secondary"\n'
    '                                string="Show Activity Log" invisible="show_chatter"/>\n'
    '                        <button name="action_toggle_chatter" type="object" class="btn-secondary"\n'
    '                                string="Hide Activity Log" invisible="not show_chatter"/>\n'
    '                    </div>'
)

BTN_RE = re.compile(
    r'[ \t]*<div class="(?:text-end|mb-2)">'
    r'(?:(?!</div>)[\s\S])*?action_toggle_chatter'
    r'(?:(?!</div>)[\s\S])*?</div>[ \t]*\n'
)
FIELD_RE = re.compile(r'[ \t]*<field name="show_chatter" invisible="1"/>[ \t]*\n')
WRAP_RE = re.compile(r'<div\b[^>]*invisible="not show_chatter"[^>]*>')
SHEET_RE = re.compile(r'<sheet[^>]*>')

def fix_wrapper(m):
    tag = re.sub(r'\s*class="[^"]*"', '', m.group(0))
    return tag.replace('<div',
        '<div class="o_form_sheet bg-transparent shadow-none p-0 mw-100"', 1)

ok = True
for f in FILES:
    p = pathlib.Path(f)
    if not p.exists():
        print(f"{f}: NOT FOUND"); ok = False; continue
    text = p.read_text(encoding="utf-8")

    removed_btns = len(BTN_RE.findall(text))
    text = BTN_RE.sub('', text)
    removed_fields = len(FIELD_RE.findall(text))
    text = FIELD_RE.sub('', text)

    if not WRAP_RE.search(text):
        print(f'{f}: NO wrapper (invisible="not show_chatter") FOUND - skipped')
        ok = False; continue
    text = WRAP_RE.sub(fix_wrapper, text)

    pos = WRAP_RE.search(text).start()
    sheets = [s for s in SHEET_RE.finditer(text) if s.end() <= pos]
    if not sheets:
        print(f"{f}: NO <sheet> before wrapper - skipped"); ok = False; continue
    s = sheets[-1]
    text = text[:s.end()] + "\n" + TOGGLE_BLOCK + text[s.end():]

    p.write_text(text, encoding="utf-8")
    n_btn = text.count('name="action_toggle_chatter"')
    n_field = text.count('<field name="show_chatter" invisible="1"/>')
    n_wrap = text.count('class="o_form_sheet bg-transparent shadow-none p-0 mw-100" invisible="not show_chatter"')
    print(f"{f}: removed btn-blocks={removed_btns} fields={removed_fields} | "
          f"final buttons={n_btn} fields={n_field} wrapper-ok={n_wrap}")
print("DONE" if ok else "DONE WITH WARNINGS")
