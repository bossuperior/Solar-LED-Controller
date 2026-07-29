import os, re
data_dir = '../data'
html_path = os.path.join(data_dir, 'index.html')

with open(html_path, 'r', encoding='utf-8') as f:
    html = f.read()

# Inline CSS
css_match = re.search(r'<link[^>]+href="/assets/([^"]+\.css)"[^>]*>', html)
if css_match:
    css_file = css_match.group(1)
    with open(os.path.join(data_dir, 'assets', css_file), 'r', encoding='utf-8') as f:
        css = f.read()
    html = html.replace(css_match.group(0), f'<style>\n{css}\n</style>')

# Inline JS
js_match = re.search(r'<script[^>]+src="/assets/([^"]+\.js)"[^>]*></script>', html)
if js_match:
    js_file = js_match.group(1)
    with open(os.path.join(data_dir, 'assets', js_file), 'r', encoding='utf-8') as f:
        js = f.read()
    html = html.replace(js_match.group(0), f'<script type="module">\n{js}\n</script>')

# Save to include/index_html.h
header_path = '../include/index_html.h'
header_content = f'''#pragma once
#include <Arduino.h>

const char index_html[] PROGMEM = R"=====({html})=====";
'''
with open(header_path, 'w', encoding='utf-8') as f:
    f.write(header_content)
print('Inlined successfully into include/index_html.h')
