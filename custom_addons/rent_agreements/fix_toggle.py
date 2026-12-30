#!/usr/bin/env python3
# Fix: Show/Hide Activity Log -> form <header> (top-left). Kills the right-side strip.
# Self-locates the module. Idempotent. Prints what it did.
import re, pathlib, sys

REL = ["views/rent_agreement_views.xml", "views/rent_owner_views.xml", "views/rent_license_views.xml"]
ROOTS = [pathlib.Path.cwd(), pathlib.Path.cwd() / "rent_agreements",
         pathlib.Path.home() / "rent_agreements",
         pathlib.Path.home() / "git_changes/custom_addons/custom_addons/rent_agreements"]
mod = next((r for r in ROOTS if all((r / f).exists() for f in REL)), None)
if not mod:
    for base in [pathlib.Path.cwd(), pathlib.Path.home() / "git_changes"]:
        for p in base.rglob("rent_agreement_views.xml"):
            if (p.parent / "rent_owner_views.xml").exists():
                mod = p.parent.parent; break
        if mod: break
if not mod:
    sys.exit("MODULE NOT FOUND - tell me the full path of rent_agreements")
print("module:", mod)

BTN = ('        <field name="show_chatter" invisible="1"/>\n'
       '        <button name="action_toggle_chatter" type="object" class="btn-secondary"\n'
       '                string="Show Activity Log" invisible="show_chatter"/>\n'
       '        <button name="action_toggle_chatter" type="object" class="btn-secondary"\n'
       '                string="Hide Activity Log" invisible="not show_chatter"/>')

for rel in REL:
    p = mod / rel
    text = p.read_text(encoding="utf-8")
    # 1) remove old show_chatter fields
    text = re.sub(r'[ \t]*<field name="show_chatter" invisible="1"/>[ \t]*\r?\n', '', text)
    # 2) remove toggle button blocks / stray toggle buttons
    while True:
        i = text.find('name="action_toggle_chatter"')
        if i == -1: break
        start, end = text.rfind('<div', 0, i), text.find('</div>', i)
        chunk = text[start:end + 6] if start != -1 and end != -1 else ''
        opening = chunk[:chunk.find('>') + 1] if chunk else ''
        if chunk and len(chunk) < 3000 and 'oe_chatter' not in chunk and 'not show_chatter' not in opening:
            ls, le = text.rfind('\n', 0, start) + 1, text.find('\n', end + 6)
            text = text[:ls] + text[(le + 1) if le != -1 else len(text):]
        else:
            ls, le = text.rfind('\n', 0, i) + 1, text.find('\n', i)
            text = text[:ls] + text[(le + 1) if le != -1 else len(text):]
    # 3) force wrapper class (keeps the log in place + hidden)
    def fix(m):
        t = re.sub(r'\s*class="[^"]*"', '', m.group(0))
        return t.replace('<div', '<div class="o_form_sheet bg-transparent shadow-none p-0 mw-100"', 1)
    text, nw = re.subn(r'<div\b[^>]*not show_chatter[^>]*>', fix, text)
    # 4) insert toggle into <header> (top-left)
    wpos = text.find('not show_chatter')
    hdr = text.rfind('<header', 0, wpos if wpos != -1 else len(text))
    if nw == 0 or wpos == -1:
        print(f"{rel}: SKIPPED - wrapper not found (is the mixin pack applied?)"); continue
    if hdr != -1:
        mend = text.index('>', hdr) + 1
    else:
        sh = text.rfind('<sheet', 0, wpos)
        if sh == -1:
            print(f"{rel}: SKIPPED - no <header>/<sheet>"); continue
        mend = sh
        BTN = '<header>\n' + BTN + '\n        </header>'
    text = text[:mend] + '\n' + BTN + text[mend:]
    p.write_text(text, encoding="utf-8")
    print(f"{rel}: OK  toggle-buttons={text.count('action_toggle_chatter')} "
          f"field={text.count('show_chatter invisible')} wrapper-class={nw} header={'yes' if hdr != -1 else 'created'}")
print("DONE - now run the upgrade")
