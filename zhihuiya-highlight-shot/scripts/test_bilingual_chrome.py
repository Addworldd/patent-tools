"""在真实 Chrome 中验证双栏段落、高亮、分句和截图布局。"""

import asyncio
from html import escape
from xml.etree import ElementTree

from PIL import Image
from playwright.async_api import async_playwright

from extract_report_data import NS, extract_figure_labels, extract_reviews_by_patent
from zy_highlighter import (
    JS_BALANCE_BILINGUAL_CAPTURE,
    JS_BILINGUAL_CAPTURE,
    JS_BILINGUAL_HIGHLIGHT,
    JS_BILINGUAL_LAYOUT,
    JS_DESCRIPTION_STATE,
    JS_PARAGRAPH_DOM,
    JS_RESOLVE_PARAGRAPHS,
    JS_UNIVERSAL_HIGHLIGHT,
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


async def check_description_and_paragraph_numbers(page):
    await page.set_content(
        '<h1>WO</h1><div class="orgin_desc"><div p="42">试验装置采用双层结构，用于保持内部温度稳定。'
        '<b class="desc-p-num">9</b></div><div p="9">这是无编号辅助文字。</div></div>'
    )
    assert await page.evaluate(JS_DESCRIPTION_STATE) == {'isChinese': True, 'count': 2}
    args = {'isChinese': True, 'translation': False, 'requests': [
        {'number': '0009', 'item': '保持内部温度稳定'}, {'number': '0042', 'item': None},
        {'number': '0008', 'item': '无编号辅助文字'},
    ]}
    match = await page.evaluate(JS_RESOLVE_PARAGRAPHS, args)
    assert match['resolved_paras'] == ['0009']
    assert match['matches'] == [{'key': '0009', 'score': 2}, None, None], match
    assert await page.evaluate(JS_UNIVERSAL_HIGHLIGHT, {'paraGroups': {'0009': ['保持内部温度稳定']}}) == {'count': 1}
    await page.set_content('<div class="orgin_desc"><p>[1] 试验装置采用双层结构，其中每层均可单独拆卸，'
                           '两侧分别留有独立安装孔。</p></div>')
    quoted = '试验装置采用双层结构，两侧分别留有独立安装孔'
    assert await page.evaluate(JS_UNIVERSAL_HIGHLIGHT, {'paraGroups': {'0001': [quoted]}}) == {'count': 2}
    assert await page.locator('.zy-hl').all_text_contents() == ['试验装置采用双层结构', '两侧分别留有独立安装孔']

    await page.set_content('<div class="orgin_desc"><div p="33">&lt;12&gt; 내부 온도를 유지하는 장치이다.</div>'
                           '<p data-p="12">＜28＞ 이 장치는 냉각 기능을 제공한다.</p>'
                           '<div p="77"><b class="d_n">【29】</b></div>'
                           '<div p="78">여기에 추가 설명을 기재한다.</div></div>')
    assert await page.evaluate(JS_DESCRIPTION_STATE) == {'isChinese': False, 'count': 3}
    args.update(isChinese=False, requests=[{'number': number, 'item': None} for number in ('0012', '0028', '0029', '0033')])
    match = await page.evaluate(JS_RESOLVE_PARAGRAPHS, args)
    assert match['resolved_paras'] == ['0012', '0028', '0029']
    assert match['matches'][-1] is None

    await page.set_content('<div class="original_desc"><div p="24">短句正文。</div></div>')
    args.update(isChinese=True, requests=[{'number': '0024', 'item': None}, {'number': '0024', 'item': '短句正文'}])
    match = await page.evaluate(JS_RESOLVE_PARAGRAPHS, args)
    assert match['resolved_paras'] == [] and match['matches'] == [None, {'key': 'dom:1', 'score': 1}]

    await page.set_content('<div class="translation-block"><div p="1">弹簧 3用于连接外部平台的支架。</div>'
                           '<div p="2">弹簧 3用于释放内部托盘的锁扣。</div></div>')
    args.update(isChinese=False, translation=True, requests=[
        {'number': '0024', 'item': {'segment': '弹簧3', 'context': '[0024] 弹簧3用于释放内部托盘的锁扣。'}}
    ])
    match = await page.evaluate(JS_RESOLVE_PARAGRAPHS, args)
    assert match['matches'] == [{'key': 'dom:2', 'score': 1}]

    await page.set_content('<div class="desc-render"><div class="pt_nodata"><p>该专利没有说明书。</p></div></div>')
    assert await page.evaluate(JS_DESCRIPTION_STATE) == {'isChinese': False, 'count': 0}
    print('PASS: Chinese WO content, Korean angle brackets, separate printed labels and empty description')


async def check_short_quotes_and_paraphrases(page):
    root = ElementTree.fromstring(f'<w:document xmlns:w="{NS["w"]}"><w:p>'
                                  '<w:r><w:t>D1：＜24＞</w:t></w:r>'
                                  '<w:r><w:rPr><w:u/></w:rPr><w:t>钢丝绳6</w:t></w:r>'
                                  '<w:r><w:t>和</w:t></w:r>'
                                  '<w:r><w:rPr><w:u/></w:rPr><w:t>弹簧3</w:t></w:r>'
                                  '</w:p></w:document>')
    items = extract_reviews_by_patent(root)['1']['para_groups']['0024']
    assert [item['segment'] for item in items] == ['钢丝绳6', '弹簧3']
    await page.set_content(
        '<div class="original_desc"><div p="25">[0024] The cable 6 moves. Adjust spring 3.</div></div>'
        '<div class="translation-block"><p data-p="8">[0024] 钢丝绳&nbsp;6移动。调整弹簧 3。</p></div>'
    )
    requests = [{'orig': '0024', 'trans': '0024', 'item': item} for item in items]
    stats = await page.evaluate(JS_BILINGUAL_HIGHLIGHT, requests)
    assert stats == {'orig': 2, 'trans': 2, 'synced': 2}, stats
    assert await page.locator('.zy-trans-hl').all_text_contents() == ['钢丝绳\xa06', '弹簧 3']
    assert await page.locator('.zy-hl').all_text_contents() == ['The cable 6 moves.', 'Adjust spring 3.']

    await page.set_content(
        '<div class="original_desc"><p>[2] The experiment confirmed the difficulty. The cover is made from metal.</p></div>'
        '<div class="translation-block"><p>[2] 在实践中，要以患者个体化的方式降低体腔压力已被证明是困难的。外壳由金属制成。</p></div>'
    )
    request = {'orig': '0002', 'trans': '0002', 'item': '在实践中已经证明，根据患者情况精准控制体腔内的压力是较为困难的'}
    assert await page.evaluate(JS_BILINGUAL_HIGHLIGHT, [request]) == {'orig': 1, 'trans': 1, 'synced': 1}
    assert await page.locator('.zy-hl').all_text_contents() == ['The experiment confirmed the difficulty.']
    assert await page.evaluate(JS_BILINGUAL_HIGHLIGHT, [
        {**request, 'item': '绿色信号灯点亮之后自动保存所有记录'}
    ]) == {'orig': 0, 'trans': 0, 'synced': 0}
    print('PASS: three-character underline, spaced literals, left synchronization and unrelated paraphrase rejection')


async def check_summary_and_pixels(page):
    await page.set_content('<h1>发明名称<br>第二行</h1><div>申请人</div>'
                           '<div>申请甲<br>申请乙<br>申请丙<br>申请丁</div>')
    result = {'pn': 'fixture'}
    await ZyHighlighter._read_summary(page, result)
    assert result['title'] == '发明名称 第二行' and result['applicant'] == '申请甲、申请乙、申请丙等'

    await page.set_content('''
        <title>US12694577B2 专利标题 - 专利详情页 - 智慧芽</title>
        <div class="abst__layout-row">
            <div class="abst__layout-label">当前申请(专利权)人</div>
            <div class="abst__layout-text"><div class="row">
                <span class="el-popover__reference-wrapper">
                    <span class="el-popover__reference">BRONCUS MEDICAL INC.</span>
                </span>
                <span class="address item">125 NICHOLSON LANE</span>
            </div></div>
        </div>
        <div class="abst__layout-row">
            <div class="abst__layout-label">[标]当前申请(专利权)人</div>
            <div class="abst__layout-text" id="applicants"></div>
        </div>
        <script>
            setTimeout(() => {
                document.getElementById('applicants').innerHTML =
                    '<div class="row"><span class="name item">堃博生物科技公司</span>' +
                    '<span class="address item">125 NICHOLSON LANE</span></div>';
            }, 500);
        </script>
    ''')
    await ZyHighlighter._read_summary(page, result)
    assert result['title'] == '专利标题' and result['applicant'] == '堃博生物科技公司'

    await page.locator('#applicants').evaluate("""el => {
        el.closest('.abst__layout-row').remove();
    }""")
    await ZyHighlighter._read_summary(page, result)
    assert result['applicant'] == 'BRONCUS MEDICAL INC.'

    await page.set_content('<h1>无法获取标题</h1><p>您访问专利详情页的频次达到了预设上限</p>')
    try:
        await ZyHighlighter._read_summary(page, result)
    except ValueError as exc:
        assert str(exc) == '智慧芽专利详情页访问频次已达上限'
    else:
        raise AssertionError('Expected a rate-limit error for the summary page')

    verify = ZyHighlighter._verify_yellow_pixels
    assert not verify(Image.new('RGB', (100, 80), '#ffe28a'))
    assert not verify(Image.new('RGB', (12, 12), '#ffeb3b'))
    assert verify(Image.new('RGB', (40, 20), '#ffeb3b'))
    print('PASS: multiline summary and strict yellow pixel verification')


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
            await check_description_and_paragraph_numbers(page)
            await check_short_quotes_and_paraphrases(page)
            await check_summary_and_pixels(page)
        finally:
            await browser.close()


if __name__ == '__main__':
    asyncio.run(main())
