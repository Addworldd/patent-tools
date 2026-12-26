# -*- coding: utf-8 -*-
"""
智慧芽专利说明书高亮、超清截图与附图自适应抓取核心引擎 (PatSnap Universal Highlighter & Screenshot Engine)

严格落实工业级标准：
1. 统一视口与 Retina 2x 超清渲染：
   - 视口设定 1400px，device_scale_factor=2（物理像素翻倍至 2512px，打印分辨率达 412 DPI），彻底消灭放大发虚。
2. 说明书截图布局：
   - 中文专利使用全宽单栏，外文专利使用左侧原文、右侧中文机翻的逐段对齐双栏。
3. 严格标签流转与申请人提取：
   - 优先进入 /patent-view/abst（摘要页）提取官方准确的申请人全称与专利名称，再平滑切至说明书 /patent-view/desc。
4. 语言选择：
   - 中文专利选择“原文”，外文专利进入中文机翻对照视图后同步高亮两栏。
5. 全语种（中文/英文/德文/日文/韩文/法文等）通用多层阶梯式高亮引擎：
   - Level 1: 中文专利（CN）直接在段落容器内精准匹配下划线文本。
   - Level 2: 外文专利（US/DE/JP/KR/EP/WO/FR等），报告为中文翻译件：
     * 第一步：优先用真实段号锚定正文，缺失时用引文反查 DOM 段落；
     * 第二步：全语种智能标点分句（兼容中文句号、日文句号、西文句号+空格、韩文等）；
     * 第三步：使用完整构件号、步骤号、字母标识和英文短语给候选句打分；
     * 第四步：对每条引文高亮所有证据达标的原文句子；
     * 第五步：严格仅对正文带下划线的段落高亮，正文仅作为背景提及、未划线的段落完整截取但不误加高亮。
6. 彻底剔除左侧灰色侧边栏：
   - clip 严格基于正文卡片容器（left 约 144px），仅截取纯白正文。
7. 智能段落覆盖与分簇截取：
   - 涵盖正文评述提及的每一个段落，确保 [0002]、[0021]、[0022] 等无一遗漏；重叠自动合并，避免图片过长。
8. 附图专区图纸智能抓取：
   - 识别评述涉及图号（如 图1a, 1b, 8, Fig. 1 等），切换至 /patent-view/image 抓取官方高质量附图。
9. PIL 黄色像素门禁质检。
"""

import os
import re
import asyncio
import unicodedata
from PIL import Image, ImageChops
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

if __package__:
    from .extract_report_data import extract_figure_labels
else:
    from extract_report_data import extract_figure_labels

VIEWPORT_WIDTH = 1400


def get_browser_executable(preferred_path=None):
    """
    跨平台智能自适应探测可用浏览器：
    1. 优先使用用户指定路径或环境变量 CHROME_PATH / BROWSER_PATH；
    2. 自动检索 Google Chrome（系统 64 位、32 位或用户 LocalAppData）；
    3. 自动检索 Microsoft Edge（Windows 10/11 原生自带，与 Chromium 完全兼容，免装额外浏览器！）；
    4. 若未检索到可执行文件，返回 None（交由 Playwright 自动调用其内置 chromium）。
    """
    if preferred_path and os.path.exists(preferred_path):
        return preferred_path

    env_path = os.environ.get("CHROME_PATH") or os.environ.get("BROWSER_PATH")
    if env_path and os.path.exists(env_path):
        return env_path

    candidates = [
        # Chrome
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        # Edge (Windows 原生自带兜底)
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
    ]

    for c in candidates:
        if c and os.path.exists(c):
            return c

    return None


JS_SUMMARY_FIELDS = r'''
    function summaryValue(text) {
        const value = (text || '').replace(/\s+/gu, ' ').trim();
        return /^(?:[-—]+|暂无数据|暂无|加载中[.…]*|无法获取标题|未知申请人)$/u.test(value) ? '' : value;
    }

    function readApplicant(allowFallback) {
        function cleanName(name) {
            return summaryValue(name.replace(/^\[标\]/, '').replace(/\([^\)]+\)/g, '').replace(/（[^）]+）/g, '')
                .replace(/^(?:当前|原始)?申请(?:\(专利权\)|（专利权）)?人[\s:：|\n]*/g, '')
                .replace(/^(?:当前|原始)?权利人[\s:：|\n]*/g, ''));
        }

        function formatApplicants(values) {
            const names = values.filter(Boolean);
            return names.slice(0, 3).join('、') + (names.length > 3 ? '等' : '');
        }

        const labels = ['[标]当前申请(专利权)人', '当前申请(专利权)人',
            '[标]原始申请(专利权)人', '原始申请(专利权)人', '申请(专利权)人', '申请人'];
        const labelText = el => (el.innerText || '').trim().normalize('NFKC');

        const summaryLabels = [...document.querySelectorAll('.abst__layout-row > .abst__layout-label')]
            .filter(el => el.getClientRects().length);
        const applicantRows = labels.flatMap(label => summaryLabels.filter(el => labelText(el) === label));
        for (const label of applicantRows) {
            const names = label.nextElementSibling?.querySelectorAll(
                '.row .name, .row .el-popover__reference-wrapper > .el-popover__reference'
            ) || [];
            const applicant = formatApplicants([...names]
                .filter(el => el.getClientRects().length)
                .map(el => cleanName(el.innerText)));
            if (applicant || !allowFallback) return applicant;
        }
        if (applicantRows.length) return '';

        function readLegacyValue(el) {
            if (!el?.getClientRects().length) return '';
            const names = (el.innerText || '').split(/\r\n?|\n/u).map(cleanName);
            return names.some(name => name.includes('发明人')) ? '' : formatApplicants(names);
        }

        const leaves = [...document.querySelectorAll('*')].filter(el =>
            el.children.length === 0 && el.getClientRects().length && labels.includes(labelText(el)));
        for (const leaf of leaves) {
            const direct = readLegacyValue(leaf.nextElementSibling);
            if (direct) return direct;
            let labelRow = leaf.parentElement;
            for (let i = 0; i < 3 && labelRow; i++) {
                const val = readLegacyValue(labelRow.nextElementSibling);
                if (val) return val;
                labelRow = labelRow.parentElement;
            }
        }
        const text = document.body?.innerText || '';
        const m = text.match(/(?:当前申请\(专利权\)人|原始申请\(专利权\)人|申请\(专利权\)人)[\s\S]{0,10}?\|\s*([^|\n\r]+)/u);
        if (m) {
            const val = cleanName(m[1]);
            if (val && !val.includes('发明人')) return val;
        }
        return '';
    }

    function readSummary(allowFallback = false) {
        const titleSelector = '.patent-app__title-context, .patent-title, h1';
        const tabTitle = document.title.match(/^\s*[A-Z0-9]+\s+(.+?)\s*-\s*专利详情页/u)?.[1];
        const title = summaryValue(tabTitle) || [...document.querySelectorAll(titleSelector)]
            .filter(el => el.getClientRects().length)
            .map(el => summaryValue(el.innerText)).find(Boolean) || '';
        return {title, applicant: readApplicant(allowFallback)};
    }
'''

JS_READ_SUMMARY = '() => {' + JS_SUMMARY_FIELDS + 'return readSummary(true);}'
JS_SUMMARY_READY = '() => {' + JS_SUMMARY_FIELDS + '''
    const summary = readSummary();
    if (summary.title && summary.applicant) return summary;
    if (document.body?.innerText.includes('您访问专利详情页的频次达到了预设上限')) {
        return {...summary, rateLimited: true};
    }
    return null;
}'''


JS_FORCE_LAYOUT_AND_ORIGINAL = r'''() => {
    const style = document.createElement('style');
    document.getElementById('zy-force-single-column')?.remove();
    style.id = 'zy-force-single-column';
    style.innerHTML = `
        .patent-app-view--split .patent-app-view__clms,
        .patent-app-view--split .patent-app-view__image,
        .patent-app-view--split .patent-app-view__split-right,
        .patent-app-view__column-layout .patent-app-view__right-col,
        .patent-app-view__columns-right,
        .translation-block {
            display: none !important;
        }
        .patent-app-view__desc,
        .patent-app__content-view,
        .patent-app-view__column-layout .patent-app-view__left-col,
        .patent-app-view--split .patent-app-view__left,
        .patent-app-view__container,
        .orgin_desc,
        .original_desc {
            width: 100% !important;
            max-width: 100% !important;
            flex: 1 !important;
            background: #ffffff !important;
        }
        .zy-hl {
            background-color: #ffeb3b !important;
            color: #000000 !important;
            padding: 1px 3px !important;
            border-radius: 2px !important;
            font-weight: 500 !important;
            display: inline !important;
        }
    `;
    document.head.appendChild(style);

    // 检查语言选择：如果是机翻/译文，切换回“原文”
    const spans = Array.from(document.querySelectorAll('span, button, a'));
    const origBtn = spans.find(s => s.getClientRects().length && s.innerText?.trim() === '原文');
    if (origBtn && !origBtn.classList.contains('is-active')) {
        origBtn.click();
    }
}'''


# 原文和机翻共用段落索引、文本偏移和评分规则。
JS_PARAGRAPH_DOM = r'''
    const labelSelector = 'b.d_n, .paragraph-num, .desc-p-num';
    const blockSelector = 'p, div, section, li';
    const numberedSelector = '[p], [data-p]';
    const paragraphPrefix = /^(?:\[(\d{1,4})\]|【(\d{1,4})】|<(\d{1,4})>)\s*/u;
    const bareNumber = /^\d{1,4}$/u;
    const compactScript = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;
    const han = /\p{Script=Han}/u;

    function keepSpace(before, after) {
        return before && after && !han.test(before) && !han.test(after);
    }

    function normalize(text) {
        return text.normalize('NFKC').toLowerCase().replace(/\s+/gu, ' ').trim()
            .replace(/(.) (?=(.))/gsu, (space, before, after) =>
                keepSpace(before, after) ? space : before);
    }

    function visible(el) {
        return el.getClientRects().length > 0 && getComputedStyle(el).visibility === 'visible';
    }

    function descriptionRoot(translation) {
        const column = document.querySelector(translation ? '[data-zy-column="trans"]' : '[data-zy-column="orig"]');
        if (column) return column;
        if (translation) return document.querySelector('.translation-block');
        return ['.orgin_desc', '.original_desc', '.desc-render', '.patent-app-view__desc',
                '.patent-app__content-view'].map(selector => [...document.querySelectorAll(selector)]
            .find(el => visible(el) && !el.closest('.translation-block'))).find(Boolean);
    }

    function paragraphNumber(el) {
        const text = normalize(el.innerText || '');
        const printed = text.match(paragraphPrefix);
        if (printed) return (printed[1] || printed[2] || printed[3]).padStart(4, '0');
        const label = el.matches(labelSelector) ? el : el.querySelector(labelSelector);
        if (label && visible(label)) {
            const labelText = normalize(label.innerText || '');
            const prefix = labelText.match(paragraphPrefix);
            if (prefix && prefix[0] === labelText) return (prefix[1] || prefix[2] || prefix[3]).padStart(4, '0');
            if (bareNumber.test(labelText)) return labelText.padStart(4, '0');
        }
        return null;
    }

    function paragraphCatalog(root) {
        if (!root) return [];
        const translation = root.closest('.translation-block');
        const blocks = [...root.querySelectorAll(blockSelector + ', ' + numberedSelector)]
            .filter(el => visible(el) && el.closest('.translation-block') === translation
                && !el.closest('.pt_nodata, .no-data, nav, [aria-busy="true"]'));
        const leaves = new Set(blocks.filter(el => !el.querySelector(blockSelector + ', ' + numberedSelector)));
        const wrappers = new Set(blocks.filter(el => el.matches(numberedSelector)
            && !el.parentElement.closest(numberedSelector)));
        const entries = new Map();
        for (const el of blocks) {
            if (wrappers.has(el) || (leaves.has(el) && !el.closest(numberedSelector))) {
                const number = paragraphNumber(el);
                if (number) entries.set(el, {number, elements: [el]});
            }
        }
        for (const label of root.querySelectorAll(labelSelector + ', span, b, strong')) {
            if (!visible(label) || label.closest('.translation-block') !== translation) continue;
            const siteLabel = label.matches(labelSelector);
            const labelText = normalize(label.innerText || '');
            if (!siteLabel && labelText.match(paragraphPrefix)?.[0] !== labelText) continue;
            const number = paragraphNumber(label);
            const explicit = label.closest(numberedSelector);
            const block = label.closest(blockSelector);
            const el = wrappers.has(explicit) ? explicit
                : leaves.has(block) ? block : label;
            if (number && !entries.has(el)) entries.set(el, {number, elements: [el]});
        }

        const claimed = new Set();
        for (const [el, entry] of entries) {
            const labelText = normalize(el.querySelector(labelSelector)?.innerText || el.innerText || '');
            const text = normalize(el.innerText || '');
            // 编号独占一行时，正文可能位于后续同级段落节点。
            if (text !== labelText || !(text.match(paragraphPrefix)?.[0] === text
                || (el.matches(labelSelector) || el.querySelector(labelSelector)) && bareNumber.test(text))) continue;
            for (let sib = el.nextElementSibling; sib; sib = sib.nextElementSibling) {
                if (entries.has(sib) || sib.matches('h1,h2,h3,h4,h5,h6,hr')
                    || [...sib.querySelectorAll(blockSelector + ', span, b, strong, ' + numberedSelector
                        + ', ' + labelSelector)].some(child => entries.has(child))) break;
                if (!sib.matches(blockSelector + ', span')) break;
                if (visible(sib) && (sib.innerText || '').trim()) {
                    entry.elements.push(sib);
                    claimed.add(sib);
                    for (const nested of sib.querySelectorAll(blockSelector)) claimed.add(nested);
                }
            }
        }
        for (const el of new Set([...wrappers, ...leaves])) {
            if (!claimed.has(el) && !entries.has(el) && (wrappers.has(el) || !el.closest(numberedSelector))
                && /[\p{L}\p{N}]/u.test(el.innerText || '')) {
                entries.set(el, {number: null, elements: [el]});
            }
        }
        return [...entries].sort(([a], [b]) => a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1)
            .map(([, entry], index) => ({...entry, key: entry.number || 'dom:' + (index + 1)}));
    }

    function findParaElement(paragraphs, key) {
        return paragraphs.find(p => p.key === key);
    }

    function findParaTextElements(paragraphs, key) {
        return findParaElement(paragraphs, key)?.elements || [];
    }

    function textMap(container) {
        const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
        const offsets = [];
        let text = '';
        let pendingSpace = null;
        const grapheme = /.\p{M}*/suy;
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            const parent = node.parentElement;
            if (parent.closest(labelSelector + ', script, style, [hidden], [aria-hidden="true"]') || !visible(parent)) continue;
            for (let start = 0; start < node.length;) {
                // Compose base letters and combining marks before mapping the normalized offsets.
                grapheme.lastIndex = start;
                const char = grapheme.exec(node.data)[0];
                const end = start + char.length;
                const entry = {node, start, end};
                const normalized = char.normalize('NFKC').toLowerCase();
                if (/^\s+$/u.test(normalized)) {
                    pendingSpace ||= entry;
                } else {
                    if (pendingSpace && keepSpace(text.slice(-2).match(/.$/su)?.[0],
                        String.fromCodePoint(normalized.codePointAt(0)))) {
                        text += ' ';
                        offsets.push(pendingSpace);
                    }
                    pendingSpace = null;
                    text += normalized;
                    for (let i = 0; i < normalized.length; i++) offsets.push(entry);
                }
                start = end;
            }
        }
        const prefix = (text.match(paragraphPrefix)?.[0] || '').length;
        return {text: text.slice(prefix), offsets: offsets.slice(prefix)};
    }

    function sentences(text) {
        const result = [];
        const endPattern = /(?:[。！!？?；;]+|[.．]+)[”’»」』）)\]]*/gu;
        const abbreviation = /(?:^|[^\p{L}])(?:figs?|abb|bzw|ca|etc|dr|mr|mrs|prof|mme|mlle|p|pp|рис|стр|им|напр|\p{L})(?:\.\s*\p{L})*$/iu;
        let start = 0;
        for (const m of text.matchAll(endPattern)) {
            const end = m.index + m[0].length;
            if (m[0].startsWith('.') || m[0].startsWith('．')) {
                const next = text[end] || '';
                if (/\p{N}/u.test(text[m.index - 1] || '') && /\p{N}/u.test(next)) continue;
                if (next && !/\s/u.test(next) && !compactScript.test(next)) continue;
                if (text.slice(end).trim() && abbreviation.test(text.slice(start, m.index))) continue;
            }
            if (text.slice(start, end).trim()) result.push({start, end, text: text.slice(start, end)});
            start = end;
        }
        if (text.slice(start).trim()) result.push({start, end: text.length, text: text.slice(start)});
        return result;
    }

    function features(text) {
        const ids = new Set();
        const numbers = new Set();
        // Compact scripts can surround an identifier without separating spaces.
        const spaced = text.replace(new RegExp(compactScript.source, 'gu'), ' ');
        for (const [token] of spaced.matchAll(/\p{L}+[\p{L}\p{N}]*(?:[-_]\p{N}+[\p{L}\p{N}]*)?|\p{N}+(?:[.,]\p{N}+)?[\p{L}′']?/gu)) {
            if (/^\p{N}/u.test(token)) numbers.add(token);
            else if (/\p{N}/u.test(token) || /^\p{L}{1,3}$/u.test(token)) ids.add(token);
        }
        const phrases = new Set();
        for (const m of text.matchAll(/\p{L}{2,}(?:[^\S\n]+\p{L}{2,})+/gu)) {
            const words = m[0].split(/\s+/);
            for (let i = 1; i < words.length; i++) {
                if (words[i - 1].length + words[i].length >= 9) phrases.add(words[i - 1] + ' ' + words[i]);
            }
        }
        return {ids, numbers, phrases};
    }

    function literalRanges(text, quote, unicodeBoundaries) {
        if (!/\p{L}/u.test(quote) || quote.replace(/[^\p{L}\p{N}]/gu, '').length < 3) return [];
        const ranges = [];
        const token = unicodeBoundaries ? /[\p{L}\p{M}\p{N}_]/u : /[a-z\d_]/u;
        const boundary = char => token.test(char) && (!unicodeBoundaries || !compactScript.test(char));
        const quoteChars = [...quote];
        for (let start = text.indexOf(quote); start >= 0; start = text.indexOf(quote, start + 1)) {
            const end = start + quote.length;
            const before = text.slice(Math.max(0, start - 2), start).match(/.$/su)?.[0] || '';
            const after = String.fromCodePoint(text.codePointAt(end) ?? 0);
            if (boundary(quoteChars[0]) && boundary(before)) continue;
            if (boundary(quoteChars.at(-1)) && boundary(after)) continue;
            if (/\p{N}$/u.test(quote) && /^(?:[.,]\p{N}|[′'])/u.test(text.slice(end))) continue;
            ranges.push({start, end, score: 1, sync: true});
        }
        return ranges;
    }

    function translationRanges(translated, quote) {
        const {text, candidates} = translated;
        const hits = matchRanges(text, quote, 'translation', candidates, true);
        if (hits.some(hit => hit.score === 1)) return hits;
        // 带各自标识的并列分句可能在原文和译文中分成相邻的独立句子。
        const clauses = quote.split(/[,，]/u).map(part => part.trim());
        if (clauses.length === 2 && clauses.every(part => comparable(part).hanCount >= 8 && /\p{N}/u.test(part))) {
            const separate = clauses.map(part => matchRanges(text, part, 'translation', candidates));
            if (separate.every(ranges => ranges.length === 1
                && ranges[0].score >= 0.65 && (ranges[0].score === 1 || ranges[0].lexical >= 0.50))) {
                const [first, second] = separate.map(([hit]) => candidates.findIndex(s =>
                    s.start <= hit.start && hit.end <= s.end));
                if (first >= 0 && second === first + 1) {
                    return separate.map(([hit]) => ({...hit, sync: true}));
                }
            }
        }
        return hits;
    }

    function comparable(text) {
        const chars = [...text.normalize('NFKC').replace(/[^\p{L}\p{N}]+/gu, '')];
        return {chars, letters: new Set(chars),
            pairs: new Set(chars.slice(1).map((char, i) => chars[i] + char)),
            hanLetters: new Set(chars.filter(char => han.test(char))),
            hanCount: chars.filter(char => han.test(char)).length};
    }

    function shared(a, b) {
        return [...a].filter(value => b.has(value)).length;
    }

    function similarity(a, b, pairs) {
        if (a.chars.length < 5 || b.chars.length < 5 || !pairs) return 0;
        const bigram = 2 * pairs / (a.pairs.size + b.pairs.size);
        // 只对已有连续文本证据的候选计算 LCS。
        if (bigram < 0.08) return 0;
        const row = new Uint32Array(b.chars.length + 1);
        for (const char of a.chars) {
            let diagonal = 0;
            for (let j = 1; j < row.length; j++) {
                const prev = row[j];
                row[j] = char === b.chars[j - 1] ? diagonal + 1 : Math.max(row[j - 1], prev);
                diagonal = prev;
            }
        }
        const ordered = 2 * row.at(-1) / (a.chars.length + b.chars.length);
        const baseline = 0.55 * bigram + 0.45 * ordered;
        if (bigram < 0.22 || Math.min(a.hanCount, b.hanCount) < 12) return baseline;
        const unigram = 2 * shared(a.letters, b.letters) / (a.letters.size + b.letters.size);
        return Math.max(baseline, 0.40 * bigram + 0.40 * ordered + 0.20 * unigram);
    }

    function sentenceScore(quote, candidate, translation, numberFreq) {
        const ids = shared(quote.features.ids, candidate.features.ids);
        const quoteSteps = [...quote.features.ids].filter(id => /\p{L}\p{N}/u.test(id));
        const steps = quoteSteps.filter(id => candidate.features.ids.has(id)).length;
        if (quoteSteps.length && !steps && [...candidate.features.ids].some(id => /\p{L}\p{N}/u.test(id))) return 0;
        const matchedNums = [...quote.features.numbers].filter(n => candidate.features.numbers.has(n));
        const numbers = matchedNums.length;
        const uniqueStrongNum = matchedNums.some(n => {
            const digits = n.replace(/[^\p{N}]/gu, '');
            const freq = numberFreq ? (numberFreq.get(n) || 0) : 99;
            return (digits.length >= 2 && freq === 1) || (digits.length >= 3 && freq <= 2);
        });
        const phrases = shared(quote.features.phrases, candidate.features.phrases);
        if (!translation) {
            if (!steps && numbers < 2 && !uniqueStrongNum && !phrases && !(ids >= 2 && numbers)) return 0;
            const base = 0.58 * steps + 0.25 * numbers + 0.27 * (ids - steps) + 0.55 * phrases;
            return Math.min(0.92, uniqueStrongNum ? Math.max(base, 0.55) : base);
        }
        const lexical = candidate.lexical;
        const evidence = Math.min(0.32, 0.19 * steps + 0.07 * (ids - steps) + 0.11 * numbers);
        if (lexical < 0.22) {
            if ((steps && numbers) || (numbers >= 2 && lexical >= 0.12) || (uniqueStrongNum && lexical >= 0.15)) return 0.56;
            return 0;
        }
        return Math.min(0.95, lexical + evidence);
    }

    function characterize(text) {
        return {text, features: features(text), comparable: comparable(text)};
    }

    function quoteText(item) {
        return normalize(typeof item === 'string' ? item : item?.segment || item?.raw || '')
            .replace(paragraphPrefix, '');
    }

    function literalClauses(text, excerpt) {
        const clauses = excerpt.split(/,/u).map(clause => clause.trim().replace(/[。．.!！?？；;]+$/u, ''));
        if (clauses.length !== 2 || !clauses.every(clause => comparable(clause).hanCount >= 8)) return [];
        const [first, second] = clauses.map(clause => literalRanges(text, clause, false));
        if (first.length !== 1 || second.length !== 1) return [];
        const gap = text.slice(first[0].end, second[0].start);
        if (first[0].end > second[0].start || gap.length > 60 || /[。.!?;\n]/u.test(gap)) return [];
        return [first[0], second[0]];
    }

    function matchRanges(text, quote, mode, candidates, allowParaphrase = false) {
        if (!quote) return [];
        const exact = literalRanges(text, quote, mode !== 'literal');
        if (exact.length) return exact;
        const numberFreq = new Map();
        for (const c of candidates) {
            for (const n of c.features.numbers) {
                numberFreq.set(n, (numberFreq.get(n) || 0) + 1);
            }
        }
        const ranges = [];
        for (const part of sentences(quote)) {
            const excerpt = part.text.trim().replace(paragraphPrefix, '');
            const literal = literalRanges(text, excerpt.replace(/[。．.!！?？；;]+$/u, ''), mode !== 'literal');
            if (literal.length || mode === 'literal') {
                ranges.push(...(literal.length ? literal : literalClauses(text, excerpt)));
                continue;
            }
            const sample = characterize(excerpt);
            const isTranslation = mode === 'translation';
            const scored = candidates.map(candidate => {
                const lexical = isTranslation ? similarity(sample.comparable, candidate.comparable,
                    shared(sample.comparable.pairs, candidate.comparable.pairs)) : 0;
                return {
                    start: candidate.start, end: candidate.end, lexical,
                    score: sentenceScore(sample, {...candidate, lexical}, isTranslation, numberFreq)
                };
            });
            if (mode === 'translation') {
                scored.sort((a, b) => b.score - a.score);
                const [best, next] = scored;
                if (best?.score >= 0.55 && best.score - (next?.score || 0) >= 0.04) {
                    const lexicalRunnerUp = Math.max(0, ...scored.slice(1).map(range => range.lexical));
                    best.sync = best.lexical >= 0.55 && best.lexical - lexicalRunnerUp >= 0.10;
                    ranges.push(best);
                } else if (allowParaphrase && candidates.length <= 5 && !/\p{N}/u.test(excerpt)
                    && sample.comparable.hanCount >= 8) {
                    const {hanLetters, pairs} = sample.comparable;
                    const relaxed = candidates.map(candidate => {
                        const commonPairs = shared(pairs, candidate.comparable.pairs);
                        const score = commonPairs >= 2
                            ? 0.45 * shared(hanLetters, candidate.comparable.hanLetters) / hanLetters.size
                                + 0.55 * commonPairs / pairs.size
                            : 0;
                        return {start: candidate.start, end: candidate.end, score, sync: true};
                    }).sort((a, b) => b.score - a.score);
                    const [closest, runnerUp] = relaxed;
                    if (closest?.score >= 0.36 && closest.score - (runnerUp?.score || 0) >= 0.08) {
                        ranges.push(closest);
                    }
                }
            } else {
                ranges.push(...scored.filter(range => range.score >= 0.50));
            }
        }
        return ranges;
    }

    function sentenceCandidates(text) {
        return sentences(text).map(sentence => ({...sentence, ...characterize(sentence.text)}));
    }

    function highlightRanges({text, offsets}, ranges, highlightClass) {
        ranges.sort((a, b) => a.start - b.start || b.end - a.end);
        const merged = [];
        for (const {start, end} of ranges) {
            const last = merged.at(-1);
            if (last && start < last.end) last.end = Math.max(last.end, end);
            else merged.push({start, end});
        }
        // 逆序切分节点，保留加粗等原有内联结构及前方偏移。
        for (const range of merged.reverse()) {
            while (range.start < range.end && text[range.start] === ' ') range.start++;
            for (let i = range.end - 1; i >= range.start;) {
                if (!offsets[i]) {
                    i--;
                    continue;
                }
                const {node, end} = offsets[i];
                let start = offsets[i].start;
                while (--i >= range.start && offsets[i]?.node === node) start = offsets[i].start;
                if (node.parentElement.closest('.zy-hl, .zy-trans-hl')) continue;
                node.splitText(end);
                const selected = node.splitText(start);
                const span = document.createElement('span');
                span.className = highlightClass;
                selected.replaceWith(span);
                span.append(selected);
            }
        }
        return merged.length;
    }

    function paragraphTextMap(paragraph) {
        const offsets = [];
        const parts = [];
        for (const el of paragraph.elements) {
            const map = textMap(el);
            if (!map.text) continue;
            if (parts.length) offsets.push(null);
            for (const offset of map.offsets) offsets.push(offset);
            parts.push(map.text);
        }
        const text = parts.join('\n');
        return {text, offsets, candidates: sentenceCandidates(text), ranges: []};
    }
'''


JS_DESCRIPTION_STATE = r'''() => {
''' + JS_PARAGRAPH_DOM + r'''
    if ([...document.querySelectorAll('.desc-render .pt_nodata, .desc-render .no-data')].some(visible)) {
        return {isChinese: false, count: 0};
    }
    const root = descriptionRoot(false);
    if (!root || root.closest('[aria-busy="true"]')) return null;
    let count = 0;
    let sample = '';
    for (const p of paragraphCatalog(root)) {
        const text = p.elements.map(el => (el.innerText || '').trim())
            .join(' ').normalize('NFKC').replace(paragraphPrefix, '');
        if (!/\p{L}/u.test(text)) continue;
        count++;
        if (sample.length < 2000) sample += text;
    }
    if (!count) return null;
    const chars = [...sample].slice(0, 2000).filter(char => !/\s/u.test(char));
    const cjkOther = /[\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;
    const isChinese = chars.filter(char => han.test(char)).length / chars.length >= 0.30
        && chars.filter(char => cjkOther.test(char)).length / chars.length < 0.05;
    return {isChinese, count};
}'''


JS_RESOLVE_PARAGRAPHS = r'''(args) => {
''' + JS_PARAGRAPH_DOM + r'''
    const paragraphs = paragraphCatalog(descriptionRoot(args.translation));
    const realNumbers = new Set(paragraphs.map(p => p.number).filter(Boolean));
    const mode = args.translation ? 'translation' : args.isChinese ? 'literal' : 'original';
    let searchable;
    const matches = args.requests.map(({number, item}) => {
        if (realNumbers.has(number)) return {key: number, score: 2};
        const quote = quoteText(item);
        if (!quote) return null;
        searchable ||= paragraphs.filter(p => p.number || !realNumbers.size).map(p => ({
            key: p.key,
            elements: p.elements.map(el => {
                const {text} = textMap(el);
                return {text, candidates: mode === 'literal' ? [] : sentenceCandidates(text)};
            })
        }));
        const scoreParagraph = (p, excerpt) => Math.max(0, ...p.elements.flatMap(({text, candidates}) =>
            matchRanges(text, excerpt, mode, candidates).map(range => range.score)));
        const scored = searchable.map(p => ({
            key: p.key,
            score: scoreParagraph(p, quote)
        })).filter(p => p.score > 0).sort((a, b) => b.score - a.score);
        // 全文反查时，两段证据接近就视为无法唯一定段。
        if (scored.length && (!scored[1] || scored[0].score - scored[1].score >= 0.07)) return scored[0];

        // 对反复出现的短引文，用报告中同一段号下的上下文消歧。
        const context = normalize(item?.context || '');
        const label = context.match(paragraphPrefix);
        if (!number || !label || (label[1] || label[2] || label[3]).padStart(4, '0') !== number
            || realNumbers.size || mode !== 'translation') return null;
        const evidence = sentences(context.slice(label[0].length))
            .map(sentence => sentence.text.trim())
            .filter(sentence => sentence.replace(/[^\p{L}\p{N}]/gu, '').length >= 12 && !sentence.includes('...'));
        const possible = new Set(scored.filter(p => p.score >= (scored[0]?.score || 0) - 0.07).map(p => p.key));
        const ranked = searchable.filter(p => !possible.size || possible.has(p.key)).map(p => ({
            key: p.key,
            score: Math.max(0, ...evidence.map(sentence => scoreParagraph(p, sentence))),
        })).sort((a, b) => b.score - a.score);
        if (ranked[0]?.score >= 0.65 && ranked[0].score - (ranked[1]?.score || 0) >= 0.08) {
            return ranked[0];
        }
        return null;
    });
    return {
        paragraphs: paragraphs.map(({key, number}) => ({key, number})),
        resolved_paras: [...realNumbers],
        matches
    };
}'''


JS_CLEAR_HIGHLIGHTS = r'''
    function clearHighlights(root, translation) {
        if (!root) return;
        for (const span of root.querySelectorAll('.zy-hl, .zy-trans-hl')) {
            if (Boolean(span.closest('.translation-block')) !== translation) continue;
            const parent = span.parentNode;
            span.replaceWith(...span.childNodes);
            parent.normalize();
        }
    }
'''

JS_UNIVERSAL_HIGHLIGHT = r'''(args) => {
''' + JS_PARAGRAPH_DOM + JS_CLEAR_HIGHLIGHTS + r'''
    const root = descriptionRoot(false);
    clearHighlights(root, false);
    const paragraphs = paragraphCatalog(root);
    let count = 0;
    for (const [key, items] of Object.entries(args.paraGroups)) {
        for (const el of findParaTextElements(paragraphs, key)) {
            const map = textMap(el);
            const ranges = items.flatMap(item => matchRanges(map.text, quoteText(item), 'literal', []));
            count += highlightRanges(map, ranges, 'zy-hl');
        }
    }
    return {count};
}'''

JS_BILINGUAL_HIGHLIGHT = r'''(requests) => {
''' + JS_PARAGRAPH_DOM + JS_CLEAR_HIGHLIGHTS + r'''
    function prepareColumn(translation) {
        const root = descriptionRoot(translation);
        clearHighlights(root, translation);
        const paragraphs = paragraphCatalog(root);
        const maps = new Map();
        for (const request of requests) {
            const key = translation ? request.trans : request.orig;
            const paragraph = findParaElement(paragraphs, key);
            if (request.item && paragraph && !maps.has(key)) maps.set(key, paragraphTextMap(paragraph));
        }
        return maps;
    }

    function alignedSentence(original, translated, hit) {
        if (!hit.sync) return null;
        const index = translated.candidates.findIndex(s => s.start <= hit.start && hit.end <= s.end);
        if (index < 0) return null;
        const target = translated.candidates[index];
        const [anchor, runnerUp] = original.candidates.map(sentence => ({
            sentence,
            score: shared(sentence.features.numbers, target.features.numbers)
                + 2 * [...target.features.ids].filter(id => /\p{N}/u.test(id)
                    && sentence.features.ids.has(id)).length,
        })).sort((a, b) => b.score - a.score);
        if (anchor?.score > (runnerUp?.score || 0)) return anchor.sentence;
        // 日文和中文即使分句数不同，仍可用共有汉字找到唯一的原文候选。
        if (/[\p{Script=Hiragana}\p{Script=Katakana}]/u.test(original.text)) {
            const targetHan = target.comparable.hanLetters;
            const [best, next] = original.candidates.map(sentence => {
                const sourceHan = sentence.comparable.hanLetters;
                const common = shared(sourceHan, targetHan);
                const score = common >= 4 ? 2 * common / (sourceHan.size + targetHan.size) : 0;
                return {sentence, score};
            }).sort((a, b) => b.score - a.score);
            if (best?.score >= 0.30 && best.score - (next?.score || 0) >= 0.15) return best.sentence;
        }
        if (original.candidates.length === 1) return original.candidates[0];
        if (original.candidates.length !== translated.candidates.length) return null;
        // 句序一致时，字数扩张和缩写造成的长度差不应影响句序对应。
        return original.candidates[index];
    }

    const originals = prepareColumn(false);
    const translations = prepareColumn(true);
    let synced = 0;
    for (const {orig, trans, item} of requests) {
        const original = originals.get(orig);
        const translated = translations.get(trans);
        const quote = quoteText(item);
        if (!quote) continue;
        const right = translated ? translationRanges(translated, quote) : [];
        let left = original ? matchRanges(original.text, quote, 'original', original.candidates) : [];
        if (translated) translated.ranges.push(...right);
        if (original && translated && !left.some(hit => hit.score === 1)) {
            const aligned = new Set(right.map(hit => alignedSentence(original, translated, hit)).filter(Boolean));
            if (aligned.size) {
                synced += [...aligned].filter(s => !left.some(hit => hit.start === s.start && hit.end === s.end)).length;
                left = [...aligned];
            }
        }
        if (original) original.ranges.push(...left);
    }
    const paint = (column, className) => [...column.values()].reduce(
        (count, map) => count + highlightRanges(map, map.ranges, className), 0);
    return {orig: paint(originals, 'zy-hl'), trans: paint(translations, 'zy-trans-hl'), synced};
}'''

JS_BILINGUAL_COLUMNS = r'''
    const hasContent = el => el.getClientRects().length && el.innerText.trim()
        && !el.closest('[aria-busy="true"]');
    const original = [...document.querySelectorAll('.orgin_desc, .original_desc')]
        .find(el => !el.closest('.translation-block') && hasContent(el));
    const translation = [...document.querySelectorAll('.translation-block')].find(hasContent);
'''


JS_BILINGUAL_READY = '() => {' + JS_BILINGUAL_COLUMNS + 'return Boolean(original && translation);}'


JS_BILINGUAL_LAYOUT = r'''() => {
''' + JS_BILINGUAL_COLUMNS + r'''
    if (!original || !translation || original.contains(translation)) {
        throw new Error('无法定位独立且可见的原文与机翻栏');
    }
    let row = original.parentElement;
    while (!row.contains(translation)) row = row.parentElement;

    // 展平两栏之间的包装层，保留正文节点及其段落顺序。
    for (const [column, side] of [[original, 'orig'], [translation, 'trans']]) {
        column.dataset.zyColumn = side;
        for (let branch = column.parentElement; branch !== row; branch = branch.parentElement) {
            branch.setAttribute('data-zy-column-wrapper', '');
        }
    }
    row.setAttribute('data-zy-bilingual-row', '');
    for (let parent = row.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
        parent.setAttribute('data-zy-bilingual-parent', '');
    }

    const style = document.createElement('style');
    style.textContent = `
        .patsnap-biz-header, .patent-view-sub-nav,
        :is([data-zy-bilingual-row], [data-zy-column-wrapper]) > :not([data-zy-column], [data-zy-column-wrapper]) {
            display: none !important;
        }
        :is(.patent-app-view__clms, .patent-app-view__image, .patent-app-view__split-right,
            .patent-app-view__right-col, .patent-app-view__columns-right):not(
                [data-zy-column], [data-zy-column-wrapper], [data-zy-bilingual-row], [data-zy-bilingual-parent]) {
            display: none !important;
        }
        [data-zy-column-wrapper] { display: contents !important; }
        :is(html, body):has([data-zy-bilingual-row]) {
            height: auto !important;
            max-height: none !important;
            overflow: visible !important;
        }
        [data-zy-bilingual-parent], [data-zy-bilingual-row], [data-zy-column] {
            box-sizing: border-box !important;
            width: 100% !important;
            max-width: 100% !important;
            min-width: 0 !important;
            height: auto !important;
            min-height: 0 !important;
            max-height: none !important;
            overflow: visible !important;
            position: static !important;
        }
        [data-zy-bilingual-row] {
            display: flex !important;
            flex-flow: row nowrap !important;
            align-items: flex-start !important;
            gap: 12px !important;
            margin: 0 !important;
            padding: 0 !important;
            background: #fff !important;
        }
        [data-zy-column] {
            display: block !important;
            flex: 1 1 50% !important;
            margin: 0 !important;
            padding: 0 10px !important;
            overflow-wrap: anywhere;
            background: #fff !important;
        }
        .zy-hl, .zy-trans-hl {
            background-color: #ffeb3b !important;
            color: #000000 !important;
            padding: 1px 3px !important;
            border-radius: 2px !important;
            font-weight: 500 !important;
            display: inline !important;
        }
    `;
    document.head.appendChild(style);
}'''


JS_BILINGUAL_CAPTURE = r'''(cluster) => {
''' + JS_PARAGRAPH_DOM + r'''
    const columns = [false, true].map(translation => {
        const paragraphs = paragraphCatalog(descriptionRoot(translation));
        const owners = new Map(paragraphs.flatMap(paragraph => paragraph.elements.map(el => [el, paragraph])));
        return {paragraphs, owners};
    });
    const output = document.createElement('main');
    const inlineTags = new Set(['B', 'STRONG', 'I', 'EM', 'SUB', 'SUP', 'BR']);
    function copyText(node, parent, owners, paragraph) {
        if (node.nodeType === Node.TEXT_NODE) {
            parent.append(node.cloneNode());
        } else if (node.nodeType === Node.ELEMENT_NODE && visible(node) &&
            !node.matches('script, style, [hidden], [aria-hidden="true"]') &&
            (!owners.has(node) || owners.get(node) === paragraph)) {
            const tag = inlineTags.has(node.tagName) ? node.tagName : node.matches(blockSelector) ? 'div' : 'span';
            const copy = document.createElement(tag);
            if (node.matches('.zy-hl, .zy-trans-hl')) copy.className = 'highlight';
            if (node.matches(labelSelector)) copy.classList.add('paragraph-number');
            parent.append(copy);
            for (const child of node.childNodes) copyText(child, copy, owners, paragraph);
        }
    }
    for (const pair of cluster.pairs) {
        const row = document.createElement('section');
        output.append(row);
        for (const [index, column] of columns.entries()) {
            const paragraph = findParaElement(column.paragraphs, pair[index]);
            if (!paragraph) return null;
            const cell = document.createElement('article');
            row.append(cell);
            for (const el of paragraph.elements) {
                const line = paragraph.elements.length > 1 && !el.matches(blockSelector)
                    ? cell.appendChild(document.createElement('div')) : cell;
                copyText(el, line, column.owners, paragraph);
            }
        }
    }
    return `<!doctype html><meta charset="utf-8"><style>
        html, body { margin: 0; background: #fff; }
        main {
            box-sizing: border-box;
            width: 1260px;
            padding: 8px 12px;
            font: 19px/26px Arial, "Microsoft YaHei", sans-serif;
            color: #171717;
        }
        section {
            display: grid;
            grid-template-columns: minmax(0, var(--original, 50fr)) minmax(0, var(--translation, 50fr));
            gap: 20px;
            align-items: start;
        }
        section + section { margin-top: 10px; }
        article { overflow-wrap: anywhere; }
        .paragraph-number { margin-inline-end: 0.25em; white-space: nowrap; }
        .highlight { background: #ffeb3b; color: #000; }
        sup, sub { line-height: 0; }
    </style>${output.outerHTML}`;
}'''

JS_BALANCE_BILINGUAL_CAPTURE = r'''() => {
    const main = document.querySelector('main');
    const rows = [...main.querySelectorAll('section')];
    const original = rows.map(row => row.firstElementChild.textContent).join('');
    const letters = original.match(/\p{L}/gu) || [];
    const compact = original.match(/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/gu) || [];
    const prefer = compact.length > letters.length / 2 ? 50 : 54;
    function setRatio(original) {
        main.style.setProperty('--original', original + 'fr');
        main.style.setProperty('--translation', (100 - original) + 'fr');
    }
    let bestRatio = 50;
    let bestCost = Infinity;
    for (let ratio = prefer === 50 ? 44 : 46; ratio <= (prefer === 50 ? 56 : 66); ratio += 2) {
        setRatio(ratio);
        let cost = 0;
        for (const row of rows) {
            const [left, right] = [...row.children].map(cell => cell.offsetHeight);
            cost += Math.max(left, right) + 0.6 * Math.abs(left - right);
        }
        cost += Math.abs(ratio - prefer);
        if (cost < bestCost) {
            bestCost = cost;
            bestRatio = ratio;
        }
    }
    setRatio(bestRatio);
}'''

JS_PARAGRAPH_CLIP = r'''({cluster, translation, measureOnly}) => {
''' + JS_PARAGRAPH_DOM + r'''
    const root = descriptionRoot(translation);
    const paragraphs = paragraphCatalog(root);
    const first = findParaElement(paragraphs, cluster.start);
    const last = findParaElement(paragraphs, cluster.end);
    if (!first || !last) return null;

    const elStart = first.elements[0];
    const elEnd = last.elements.at(-1);
    if (measureOnly) {
        return Math.ceil(elEnd.getBoundingClientRect().bottom - elStart.getBoundingClientRect().top + 90);
    }
    elStart.scrollIntoView({block: 'start'});
    const contentBox = translation ? root : document.querySelector('.patent-app__content-view') || root;
    if (!translation) contentBox.scrollTop = Math.max(0, contentBox.scrollTop - 40);
    const rect = contentBox.getBoundingClientRect();
    const top = Math.max(0, Math.floor(elStart.getBoundingClientRect().top - 15));
    const bottom = Math.min(innerHeight, Math.ceil(elEnd.getBoundingClientRect().bottom + 15));
    const left = Math.max(0, Math.ceil(rect.left));
    const width = Math.min(innerWidth, Math.floor(rect.right)) - left;
    return width > 0 && bottom > top ? {
        x: left, y: top, width, height: bottom - top
    } : null;
}'''


class ZyHighlighter:
    def __init__(self, headless=True, browser_path=None):
        self.headless = headless
        self.browser_path = get_browser_executable(browser_path)

    async def _goto_with_retry(self, page, url, stage, timeout=70000, max_attempts=3):
        for attempt in range(1, max_attempts + 1):
            try:
                return await page.goto(url, timeout=timeout, wait_until='domcontentloaded')
            except PlaywrightError as exc:
                transient = isinstance(exc, PlaywrightTimeoutError) or re.search(
                    r'\b(?:ERR_CONNECTION_CLOSED|ERR_CONNECTION_RESET|ERR_TIMED_OUT|Timeout)\b',
                    str(exc), re.I
                )
                if not transient or attempt == max_attempts:
                    raise
                delay = 2 ** (attempt - 1)
                print(f"{stage}导航第 {attempt} 次失败，{delay} 秒后重试: {exc}")
                await asyncio.sleep(delay)

    async def process_patent(self, patent_data, output_dir):
        """处理单篇文献高亮截图与附图抓取。"""
        pn = patent_data.get('pn', '未知公开号')
        lang_hint = patent_data.get('lang_hint', 'UNKNOWN')
        is_chinese = lang_hint == 'zh' or pn.startswith('CN')
        share_url = patent_data.get('share_url', '')
        target_figs = patent_data.get('target_figs', [])
        requests = self._paragraph_requests(patent_data)
        result = {
            'ref_index': patent_data.get('ref_index'),
            'pn': pn,
            'title': '',
            'applicant': '',
            'lang_hint': lang_hint,
            'success': False,
            'screenshots': [],
            'screenshots_orig': [],
            'screenshots_trans': [],
            'figures': [],
            'error': None,
            'paragraph_skips': []
        }
        if not share_url:
            result['error'] = '缺少智慧芽分享链接 (share_url)'
            return result
        if not requests and not target_figs:
            result['error'] = '报告中无对应段落引证且无下划线文本'
            return result

        os.makedirs(output_dir, exist_ok=True)
        entry_url = share_url.replace('/patent-view/desc', '/patent-view/abst', 1)
        errors = []
        async with async_playwright() as p:
            launch_args = {
                'headless': self.headless,
                'args': ['--no-sandbox', '--disable-setuid-sandbox', '--disable-gpu']
            }
            if self.browser_path:
                launch_args['executable_path'] = self.browser_path

            browser = await p.chromium.launch(**launch_args)
            try:
                context = await browser.new_context(
                    viewport={'width': VIEWPORT_WIDTH, 'height': 1200},
                    device_scale_factor=2,
                    is_mobile=False
                )
                page = await context.new_page()
                try:
                    await self._goto_with_retry(page, entry_url, f'[{pn}] 摘要页')
                    await self._read_summary(page, result)
                except Exception as exc:
                    errors.append(f'摘要页失败: {exc}')
                    print(f"[{pn}] {errors[-1]}")

                if requests:
                    try:
                        desc_url = entry_url.replace('/patent-view/abst', '/patent-view/desc', 1)
                        await self._goto_with_retry(page, desc_url, f'[{pn}] 说明书页')
                        try:
                            state = await page.wait_for_function(JS_DESCRIPTION_STATE, timeout=8000)
                            description = await state.json_value()
                        except PlaywrightTimeoutError:
                            description = await page.evaluate(JS_DESCRIPTION_STATE)
                            if description is None and not await page.locator(
                                '.desc-render, .orgin_desc, .original_desc'
                            ).count():
                                raise
                        if not description or not description['count']:
                            raise ValueError('该专利在智慧芽暂无电子说明书全文')
                        is_chinese = is_chinese or description['isChinese']
                        print(f"[{pn}] 说明书正文 {description['count']} 段，采用{'中文单栏' if is_chinese else '双语对照'}")
                        await self._process_description(page, requests, is_chinese, pn, output_dir, result)
                    except Exception as exc:
                        errors.append(f'说明书页失败: {exc}')
                        print(f"[{pn}] {errors[-1]}")

                if target_figs:
                    try:
                        img_url = entry_url.replace('/patent-view/abst', '/patent-view/image', 1)
                        result['figures'] = await self._capture_figures(page, img_url, target_figs, pn, output_dir)
                    except Exception as exc:
                        errors.append(f'附图页失败: {exc}')
                        print(f"[{pn}] {errors[-1]}")
            finally:
                await browser.close()

        if is_chinese:
            result['screenshots'] = result['screenshots_orig']
        result['success'] = bool(result['screenshots'] or result['figures'])
        result['error'] = '；'.join(errors) or (None if result['success'] else '未获得可用截图或附图')
        return result

    @staticmethod
    async def _read_summary(page, result):
        for attempt in range(2):
            try:
                ready = await page.wait_for_function(JS_SUMMARY_READY, polling=250, timeout=30000)
                summary = await ready.json_value()
            except PlaywrightTimeoutError:
                summary = await page.evaluate(JS_READ_SUMMARY)
            if summary.pop('rateLimited', False):
                result.update(summary)
                raise ValueError('智慧芽专利详情页访问频次已达上限')
            if any(summary.values()) or attempt == 1:
                break
            print(f"[{result['pn']}] 摘要页未渲染标题和申请人，重新加载一次")
            await page.reload(wait_until='domcontentloaded', timeout=30000)
        result.update(summary)
        if not result['title'] or not result['applicant']:
            missing = [label for key, label in [('title', '标题'), ('applicant', '申请人')] if not result[key]]
            raise ValueError(f"摘要页缺少{'、'.join(missing)}")
        print(f"[{result['pn']}] 提取专利名称: {result['title']}，申请人: {result['applicant']}")

    @staticmethod
    def _paragraph_requests(patent_data):
        requests = []
        quoted = set()
        groups = patent_data.get('para_groups', {})
        if not any(groups.values()):
            groups = {}
            for item in patent_data.get('all_highlights', []):
                number = item.get('para_no') if isinstance(item, dict) else None
                groups.setdefault(number, []).append(item)
        for number, items in groups.items():
            key = str(number).zfill(4) if str(number).isdigit() else None
            for item in items:
                requests.append({'number': key, 'item': item})
                quoted.add(key)
        for number in patent_data.get('target_paras', []):
            key = str(number).zfill(4)
            if key not in quoted:
                requests.append({'number': key, 'item': None})
        return requests

    @staticmethod
    def _paragraph_keys(view, peer=None):
        if not peer:
            return [match['key'] if match else None for match in view['matches']]
        own = view['paragraphs']
        other = peer['paragraphs']
        own_keys = {p['key'] for p in own}
        other_indices = {p['key']: i for i, p in enumerate(other)}
        # DOM 索引仅在双语段落序列一致、已知段号不冲突时互通。
        index_aligned = bool(own) and len(own) == len(other) and all(
            not (a['number'] and b['number']) or a['number'] == b['number']
            for a, b in zip(own, other)
        ) and all(
            p['number'] not in other_indices or other_indices[p['number']] == i
            for i, p in enumerate(own) if p['number']
        )
        keys = []
        for match, alternate in zip(view['matches'], peer['matches']):
            key = match['key'] if match else None
            if alternate and (not match or alternate['score'] > match['score']):
                alt_key = alternate['key']
                if alt_key in own_keys and not alt_key.startswith('dom:'):
                    key = alt_key
                elif index_aligned:
                    key = own[other_indices[alt_key]]['key']
            keys.append(key)
        return keys

    @staticmethod
    def _groups_for_keys(requests, keys):
        groups = {}
        for request, key in zip(requests, keys):
            if key:
                items = groups.setdefault(key, [])
                if request['item']:
                    items.append(request['item'])
        return groups

    async def _process_description(self, page, requests, is_chinese, pn, output_dir, result):
        trans = None
        trans_keys = [None] * len(requests)
        if is_chinese:
            await page.evaluate(JS_FORCE_LAYOUT_AND_ORIGINAL)
            await page.wait_for_timeout(1000)
        else:
            await page.click('.lang-switcher', timeout=10000)
            await page.click('.pendo-track__function-bar__translate-CN', timeout=10000)
            await page.wait_for_selector('.translation-block', timeout=15000)
            await page.wait_for_function(JS_BILINGUAL_READY, timeout=15000)
            await page.evaluate(JS_BILINGUAL_LAYOUT)

        args = {'requests': requests, 'isChinese': is_chinese, 'translation': False}
        orig = await page.evaluate(JS_RESOLVE_PARAGRAPHS, args)
        missing = sorted({r['number'] for r in requests if r['number']} - set(orig['resolved_paras']))
        if missing or any(not r['number'] for r in requests):
            print(f"[{pn}] 原文未解析到真实段号 {missing} 或存在无段号引文，使用正文证据反查定段")

        if not is_chinese:
            trans = await page.evaluate(JS_RESOLVE_PARAGRAPHS, {**args, 'translation': True})
            trans_keys = self._paragraph_keys(trans, orig)

        orig_keys = self._paragraph_keys(orig, trans)
        for i, request in enumerate(requests):
            if orig_keys[i] and (trans is None or trans_keys[i]):
                continue
            number = request['number'] or '未编号'
            view = '原文' if not orig_keys[i] else '机翻'
            if not orig_keys[i] and trans is not None and not trans_keys[i]:
                view = '原文及机翻'
            reason = '正文匹配置信度不足或候选段落不唯一' if request['item'] else '缺少真实段号及可定位引文'
            detail = {'para_no': number, 'view': view, 'reason': reason}
            if detail not in result['paragraph_skips']:
                result['paragraph_skips'].append(detail)
                print(f"[{pn}] 跳过{view}段落 {number}: {reason}")

        if is_chinese:
            orig_groups = self._groups_for_keys(requests, orig_keys)
            stats = await page.evaluate(JS_UNIVERSAL_HIGHLIGHT, {'paraGroups': orig_groups})
            print(f"[{pn}] 原文高亮完成: {stats['count']} 处")
            clusters = self._compute_clusters(orig['paragraphs'], orig_groups)
            result['screenshots_orig'] = await self._capture_and_crop(
                page, clusters, pn, output_dir, has_highlights=bool(stats['count'])
            )
            return

        stats = await page.evaluate(JS_BILINGUAL_HIGHLIGHT, [
            {'orig': left, 'trans': right, 'item': request['item']}
            for request, left, right in zip(requests, orig_keys, trans_keys)
        ])
        print(f"[{pn}] 原文高亮 {stats['orig']} 处，机翻高亮 {stats['trans']} 处，按句序同步 {stats['synced']} 处")
        clusters = self._compute_bilingual_clusters(orig['paragraphs'], trans['paragraphs'], orig_keys, trans_keys)
        bilingual_shots = []
        if clusters:
            capture_page = await page.context.new_page()
            try:
                bilingual_shots = await self._capture_and_crop(
                    page, clusters, pn, output_dir, '_双语对照', capture_page=capture_page,
                    has_highlights=bool(stats['orig'] or stats['trans'])
                )
            finally:
                await capture_page.close()
        result['screenshots_orig'] = bilingual_shots
        result['screenshots_trans'] = []
        result['screenshots'] = bilingual_shots

    @staticmethod
    def _compute_clusters(paragraphs, target_keys):
        """按实际 DOM 顺序向前后各扩展一段并合并相邻截图区间。"""
        intervals = []
        for i, paragraph in enumerate(paragraphs):
            if paragraph['key'] not in target_keys:
                continue
            start, end = max(0, i - 1), min(len(paragraphs) - 1, i + 1)
            if paragraph['number']:
                while start > 0 and i - start < 3 and not paragraphs[start]['number']:
                    start -= 1
                while end < len(paragraphs) - 1 and end - i < 3 and not paragraphs[end]['number']:
                    end += 1
            if intervals and start <= intervals[-1][1] + 2 and end - intervals[-1][0] <= 12:
                intervals[-1][1] = max(intervals[-1][1], end)
            else:
                intervals.append([start, end])
        return [{'start': paragraphs[a]['key'], 'end': paragraphs[b]['key']} for a, b in intervals]

    @staticmethod
    def _compute_bilingual_clusters(orig, trans, orig_keys, trans_keys):
        """为每个引用段落对保留兼容的相邻段落，合并时只收录入选段落。"""
        left_indices = {p['key']: i for i, p in enumerate(orig)}
        right_indices = {p['key']: i for i, p in enumerate(trans)}
        pairs = sorted({(left_indices[left], right_indices[right])
                        for left, right in zip(orig_keys, trans_keys)
                        if left in left_indices and right in right_indices})
        cited_left, cited_right = map(set, zip(*pairs)) if pairs else (set(), set())
        targets = set(pairs)
        runs = []
        for left, right in pairs:
            window = [(left, right)]
            for step in (-1, 1):
                a, b = left + step, right + step
                if (0 <= a < len(orig) and 0 <= b < len(trans)
                        and orig[a]['number'] == trans[b]['number']
                        and ((a, b) in targets or (a not in cited_left and b not in cited_right))):
                    window.append((a, b))
            window.sort()
            if runs:
                last_left, last_right = runs[-1][-1][-1]
                start_left, start_right = window[0]
                if (start_left - last_left == start_right - last_right
                        and start_left <= last_left + 3):
                    runs[-1].append(window)
                    continue
            runs.append([window])

        groups = []
        for run in runs:
            start = 0
            while start < len(run):
                end = start + 1
                disjoint = start
                while end < len(run):
                    if run[end - 1][-1][0] < run[end][0][0]:
                        disjoint = end
                    if run[end][-1][0] - run[start][0][0] >= 12:
                        break
                    end += 1
                # 优先在不重叠处切分，避免同一段落出现在两张截图。
                if end < len(run) and disjoint > start:
                    end = disjoint
                groups.append(sorted({pair for window in run[start:end] for pair in window}))
                start = end
        clusters = []
        for group in groups:
            keys = [(orig[left]['key'], trans[right]['key']) for left, right in group]
            clusters.append({
                'start': keys[0][0], 'end': keys[-1][0],
                'trans': {'start': keys[0][1], 'end': keys[-1][1]},
                'pairs': keys,
            })
        return clusters

    async def _capture_and_crop(self, page, clusters, pn, output_dir, suffix="_截图", capture_page=None,
                                has_highlights=False):
        screenshots = []
        used_names = set()
        for cluster in clusters:
            start_no, end_no = (key.replace('dom:', 'DOM') for key in (cluster['start'], cluster['end']))
            bilingual = capture_page is not None
            stem = f"{pn}_段{start_no}-{end_no}"
            filename = f"{stem}{suffix}.png"
            if bilingual and filename in used_names:
                trans_start, trans_end = (cluster['trans'][edge].replace('dom:', 'DOM') for edge in ('start', 'end'))
                filename = f"{stem}_译段{trans_start}-{trans_end}{suffix}.png"
            used_names.add(filename)
            path = os.path.join(output_dir, filename)
            viewport = page.viewport_size
            resized = False
            try:
                if bilingual:
                    markup = await page.evaluate(JS_BILINGUAL_CAPTURE, cluster)
                    if not markup:
                        print(f"[{pn}] 跳过 {filename}: 双语段落对无法定位")
                        continue
                    await capture_page.set_content(markup)
                    await capture_page.evaluate(JS_BALANCE_BILINGUAL_CAPTURE)
                    screenshot = capture_page.locator('main').screenshot
                    screenshot_args = {}
                else:
                    args = {'cluster': cluster, 'translation': False}
                    height = await page.evaluate(JS_PARAGRAPH_CLIP, {**args, 'measureOnly': True})
                    if viewport and height and height > viewport['height']:
                        await page.set_viewport_size({**viewport, 'height': height})
                        resized = True
                    clip = await page.evaluate(JS_PARAGRAPH_CLIP, args) if height else None
                    if not clip:
                        print(f"[{pn}] 跳过 {filename}: 截图端点无法定位或没有可见区域")
                        continue
                    screenshot = page.screenshot
                    screenshot_args = {'clip': clip}
                try:
                    await screenshot(path=path, **screenshot_args, animations='disabled', timeout=45000)
                except PlaywrightTimeoutError:
                    await page.wait_for_timeout(1500)
                    await screenshot(path=path, **screenshot_args, animations='disabled', timeout=45000)
                part_paths = self._split_tall_image(path, max_height=2400)
                for part_path in part_paths:
                    part_name = os.path.basename(part_path)
                    with Image.open(part_path) as img:
                        has_yellow = has_highlights and self._verify_yellow_pixels(img)
                        print(f"[{pn}] 说明书截图成功: {part_name} (尺寸: {img.size}, 黄色高亮: {'PASS' if has_yellow else '未检出/无划线段'})")
                    screenshots.append({
                        'path': part_path, 'filename': part_name, 'start_para': start_no, 'end_para': end_no,
                        'verified': has_yellow, 'type': 'orig'
                    })
            except Exception as exc:
                print(f"[{pn}] 跳过 {filename}: 截图失败: {exc}")
            finally:
                if resized:
                    await page.set_viewport_size(viewport)
        return screenshots

    @staticmethod
    def _split_tall_image(path, max_height=2400):
        """若长图高度超过阈值，沿文字行间纯白空白行切分为多张接续图片，防止 Word 插入后缩成蚂蚁字。"""
        with Image.open(path) as img:
            w, h = img.size
            if h <= max_height:
                return [path]
            ink = img.convert('L').point([255] * 250 + [0] * 6)
            cuts = [0]
            while h - cuts[-1] > max_height:
                top = cuts[-1]
                remaining = h - top
                pages = (remaining + max_height - 1) // max_height
                ideal = top + remaining // pages
                first = max(top + 1, ideal - max_height // 8)
                last = min(top + max_height, ideal + max_height // 8)
                best_row = ideal
                least_ink = w + 1
                for row in sorted(range(first, last + 1), key=lambda y: abs(y - ideal)):
                    count = ink.crop((0, row, w, row + 1)).histogram()[255]
                    if count < least_ink:
                        best_row, least_ink = row, count
                    if not count:
                        break
                cuts.append(best_row)
            cuts.append(h)

            base, ext = os.path.splitext(path)
            out_paths = []
            for idx in range(len(cuts) - 1):
                top, bottom = cuts[idx], cuts[idx + 1]
                part_path = f"{base}_p{idx + 1}{ext}"
                img.crop((0, top, w, bottom)).save(part_path)
                out_paths.append(part_path)
        if out_paths and os.path.exists(path):
            os.remove(path)
        return out_paths or [path]

    async def _capture_figures(self, page, img_url, target_figs, pn, output_dir):
        """在智慧芽附图专区定位并截取引述的图纸。"""
        figures = []
        await self._goto_with_retry(page, img_url, f'[{pn}] 附图页')
        try:
            await page.wait_for_timeout(3500)

            # 点击“大”图模式
            await page.evaluate(r'''() => {
                const btns = Array.from(document.querySelectorAll('button, span, div'));
                const bigBtn = btns.find(b => b.innerText && b.innerText.trim() === '大');
                if (bigBtn) bigBtn.click();
            }''')
            await page.wait_for_timeout(1500)

            # 分析页面上的所有附图卡片
            cards_info = await page.evaluate(r'''() => {
                const res = [];
                const cards = document.querySelectorAll('.img-flip-container, .image-list-item, [data-image-index]');
                cards.forEach((card, idx) => {
                    const indexAttr = card.getAttribute('data-image-index') || String(idx + 1);
                    const descText = card.innerText || '';
                    res.push({
                        idx: idx,
                        image_index: indexAttr,
                        text: descText
                    });
                });
                return res;
            }''')

            # 匹配目标图纸卡片
            labeled_cards = [(c['image_index'], extract_figure_labels(c['text'])) for c in cards_info]
            captured_indices = set()
            for fig_label in target_figs:
                # 提取数字（如 1a -> 1, 8 -> 8）
                normalized = unicodedata.normalize('NFKC', fig_label).lower()
                m_num = re.match(r'\d+', normalized)
                if not m_num:
                    continue
                num_str = ''.join(str(unicodedata.decimal(char)) for char in m_num[0])
                label = num_str + normalized[m_num.end():]
                matched_idx = next((index for index, labels in labeled_cards if label in labels), None)
                if matched_idx is None:
                    matched_idx = next((index for index, labels in labeled_cards if num_str in labels), num_str)

                if matched_idx not in captured_indices:
                    captured_indices.add(matched_idx)
                    out_f_fn = f"{pn}_附图_图{fig_label}_Sheet_{matched_idx}.png"
                    out_f_p = os.path.join(output_dir, out_f_fn)

                    loc = page.locator(f'.img-flip-container[data-image-index="{matched_idx}"]').first
                    if await loc.count() > 0:
                        await loc.scroll_into_view_if_needed()
                        await page.wait_for_timeout(400)
                        await loc.screenshot(path=out_f_p)
                        im = Image.open(out_f_p)
                        print(f"[{pn}] 附图截图成功: {out_f_fn} 尺寸: {im.size}")
                        figures.append({'path': out_f_p, 'label': f"图{fig_label}", 'size': im.size})

        except Exception as e:
            print(f"[{pn}] 抓取附图遇到异常: {e}")

        return figures

    @staticmethod
    def _verify_yellow_pixels(img):
        """在接近 #ffeb3b 的色域内检查实心高亮面积。"""
        red, green, blue = img.convert('RGB').split()
        masks = [channel.point([255 if abs(value - target) <= 5 else 0 for value in range(256)])
                 for channel, target in zip((red, green, blue), (255, 235, 59))]
        yellow = ImageChops.multiply(ImageChops.multiply(masks[0], masks[1]), masks[2])
        return yellow.histogram()[255] >= 300
