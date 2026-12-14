"""在真实 Chrome 中验证双栏段落、高亮、分句和截图布局。"""

import asyncio
from html import escape

from playwright.async_api import async_playwright

from extract_report_data import extract_figure_labels
from zy_highlighter import (
    JS_BALANCE_BILINGUAL_CAPTURE,
    JS_BILINGUAL_CAPTURE,
    JS_BILINGUAL_HIGHLIGHT,
    JS_BILINGUAL_LAYOUT,
    JS_PARAGRAPH_DOM,
    JS_RESOLVE_PARAGRAPHS,
    ZyHighlighter,
)


QUOTE = '检测器稳定温度并记录测量结果'
FIXTURES = {
    'ja': (
        '準備を行う。',
        '検出器が温度を安定させて測定結果を記録する。',
        '次に装置を停止する。補助表示を閉じる。',
    ),
    'ko': (
        '장치 점검을 시작한다．',
        '검출기는 온도를 안정화하고 측정 결과를 기록한다．',
        '그다음 장치를 정지한다！',
    ),
    'de': (
        'Die Äußerung in Abb. 2 zeigt 3.14 Einheiten. ',
        'Der Prüfer überwacht die Temperatur und erfasst die Größe des Meßwerts. ',
        'Danach schließt er das Gehäuse.',
    ),
    'fr': (
        'La fig. 2 présente une valeur de 3,14 unités. ',
        'Le détecteur stabilise la température puis consigne les résultats mesurés. ',
        'Après cela, le capot est fermé.',
    ),
    'ru': (
        'На рис. 2 показано значение 3.14 единицы. ',
        'Датчик стабилизирует температуру и записывает результаты измерения. ',
        'Затем устройство выключается.',
    ),
    'en': (
        'The apparatus in Fig. 2 reports 3.14 units. ',
        'The detector stabilizes the temperature and records the measurements. ',
        'Finally, the apparatus shuts down.',
    ),
}


def paragraphs(numbers):
    return [{'key': str(n) if n is not None else f'dom:{i + 1}',
             'number': str(n) if n is not None else None}
            for i, n in enumerate(numbers)]


def check_clusters():
    cluster = ZyHighlighter._compute_bilingual_clusters
    left = paragraphs([10, 11, 12, 13, 14])
    right = paragraphs([10, 11, 12, 99, 14])
    assert cluster(left, right, ['12'], ['12'])[0]['pairs'] == [('11', '11'), ('12', '12')]
    assert cluster(left, right, ['10'], ['10'])[0]['pairs'] == [('10', '10'), ('11', '11')]
    assert cluster(left, right, ['missing'], ['12']) == []
    unnumbered = paragraphs([None, 12, None])
    assert cluster(unnumbered, unnumbered, ['12'], ['12'])[0]['pairs'] == [
        ('dom:1', 'dom:1'), ('12', '12'), ('dom:3', 'dom:3'),
    ]
    assert cluster(left, unnumbered, ['12'], ['12'])[0]['pairs'] == [('12', '12')]
    sequence = paragraphs(range(1, 26))
    close, far = cluster(sequence, sequence, ['2', '7', '20'], ['2', '7', '20'])
    assert [int(a) for a, _ in close['pairs']] == [1, 2, 3, 6, 7, 8]
    assert [int(a) for a, _ in far['pairs']] == [19, 20, 21]
    keys = list(map(str, range(2, 24)))
    groups = cluster(sequence, sequence, keys, keys)
    assert all(int(group['end']) - int(group['start']) < 12 for group in groups)
    for key in keys:
        assert any({str(int(key) + offset) for offset in (-1, 0, 1)}
                   <= {a for a, _ in group['pairs']} for group in groups)
    spaced = ['2', '6', '7', '11', '12', '15']
    first, second = cluster(sequence, sequence, spaced, spaced)
    assert first['end'] == '8' and second['start'] == '10'
    print('PASS: boundaries, conflicting labels, unnumbered pairs, nearby windows and 12-row span')


def source_column(lang, source):
    if lang == 'ja':
        return (
            '<span>【００１１】</span><p>前の補助段落。</p>'
            f'<div><b>【００１２】</b></div><p>{escape(source[0])}</p>'
            f'<div><p><em>{escape(source[1])}</em></p><p>{escape(source[2])}</p></div>'
            '<p>【００１３】</p><p>後ろの補助段落。</p><p>補助段落の続き。</p>'
            '<p>【００１４】離れた段落。</p>'
        )
    return (
        f'<p>[0011] {escape(source[0] * 3)}</p>'
        f'<p>[0012] {escape("".join(source))}</p>'
        f'<p>[0013] {escape(source[2] * 3)}</p><p>[0014] Outside.</p>'
    )


async def check_locale(page, capture, lang, source):
    translation = (
        f'<p data-p="0011">[0011] {QUOTE}。这是前方辅助段落，重复关键词供对照。</p>'
        '<p data-p="００９９"><b class="d_n">[００１２]</b> 这些说明用于介绍装置的初始状态。'
        f'{QUOTE}。随后按规定停止装置并关闭外壳。</p>'
        '<p>[0013] 这是随后出现的辅助段落，用于阅读后续内容。</p>'
        '<p>[0014] 这是远处的段落。</p>'
    )
    await page.set_content(
        f'<div><div class="original_desc" lang="{lang}">{source_column(lang, source)}</div>'
        f'<div class="translation-block">{translation}</div></div>'
    )
    await page.evaluate(JS_BILINGUAL_LAYOUT)
    requests = [{'number': '0012', 'item': QUOTE}]
    args = {'requests': requests, 'isChinese': False}
    left = await page.evaluate(JS_RESOLVE_PARAGRAPHS, {**args, 'translation': False})
    right = await page.evaluate(JS_RESOLVE_PARAGRAPHS, {**args, 'translation': True})
    original_keys = ZyHighlighter._paragraph_keys(left, right)
    translated_keys = ZyHighlighter._paragraph_keys(right, left)
    assert original_keys == translated_keys == ['0012'], (lang, left, right)
    clusters = ZyHighlighter._compute_bilingual_clusters(
        left['paragraphs'], right['paragraphs'], original_keys, translated_keys,
    )
    assert len(clusters) == 1
    assert clusters[0]['pairs'] == [(n, n) for n in ('0011', '0012', '0013')], clusters
    for _ in range(2):
        stats = await page.evaluate(JS_BILINGUAL_HIGHLIGHT, [{'orig': '0012', 'trans': '0012', 'item': QUOTE}])
        assert stats == {'orig': 1, 'trans': 1, 'synced': 1}, (lang, stats)
    await capture.set_content(await page.evaluate(JS_BILINGUAL_CAPTURE, clusters[0]))
    await capture.evaluate(JS_BALANCE_BILINGUAL_CAPTURE)
    rows = capture.locator('main > section')
    assert await rows.count() == 3
    assert await rows.nth(0).locator('.highlight').count() == 0
    assert await rows.nth(2).locator('.highlight').count() == 0
    painted = await rows.nth(1).locator('.highlight').all_text_contents()
    assert [part.strip() for part in painted] == [source[1].strip(), QUOTE], (lang, painted)
    target = await rows.nth(1).inner_text()
    assert source[0].strip() in target and source[2].strip() in target
    if lang == 'ja':
        assert '補助段落の続き。' in await rows.nth(2).inner_text()
        assert '【００１２】' in target
    widths = await rows.nth(1).locator('article').evaluate_all('(cells) => cells.map(c => c.offsetWidth)')
    percent = round(100 * widths[0] / sum(widths))
    lower, upper = (44, 56) if lang in ('ja', 'ko') else (46, 66)
    assert lower <= percent <= upper, (lang, percent)
    screenshot = await capture.locator('main').screenshot()
    assert screenshot.startswith(b'\x89PNG')
    print(f'PASS: {lang}, row highlights 0/2/0, both adjacent paragraphs, widths {percent}:{100 - percent}')


async def check_unicode(page):
    result = await page.evaluate('() => {' + JS_PARAGRAPH_DOM + r'''
        const corpus = 'Voir p. 3 puis la fig. 4. Größe 3.14 bleibt. 값입니다． 次の文。';
        return {
            sentences: sentences(normalize(corpus)).map(s => s.text.trim()),
            ids: [...features(normalize('測定 Ｓ１０１ と Ä3、Б２')).ids],
            exact: literalRanges(normalize('préfixé préfixéx'), 'préfixé', true).length,
            japanese: literalRanges(normalize('前に温度測定を行う'), '温度測定', true).length
        };
    }''')
    assert result == {
        'sentences': ['voir p. 3 puis la fig. 4.', 'größe 3.14 bleibt.', '값입니다.', '次の文。'],
        'ids': ['s101', 'ä3', 'б2'], 'exact': 1, 'japanese': 1,
    }, result
    assert extract_figure_labels('図２Ａ、３。도４. Abb. ５Ä. Рис. ６Б. Voir fig. ７C.') == [
        '2a', '3', '4', '5ä', '6б', '7c',
    ]
    assert extract_figure_labels('参见Fig. 2a；config 80；Abbildung 11') == ['2a', '11']
    print('PASS: Unicode match boundaries, normalized identifiers, abbreviations, decimals and figure labels')


async def main():
    check_clusters()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel='chrome')
        try:
            context = await browser.new_context(viewport={'width': 1400, 'height': 1200}, device_scale_factor=2)
            page = await context.new_page()
            capture = await context.new_page()
            await check_unicode(page)
            for lang, source in FIXTURES.items():
                await check_locale(page, capture, lang, source)
        finally:
            await browser.close()


if __name__ == '__main__':
    asyncio.run(main())
