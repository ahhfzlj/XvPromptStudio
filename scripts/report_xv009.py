"""Recalculate XV-009 evidence from CLI / HTTP checkpoints. No model or network access."""
from pathlib import Path
from statistics import mean
from hashlib import sha256
import json,re
from eval_xv009 import ROOT,P,OUT,CASES,ABC,MODEL


def read(path):
    return json.loads(path.read_text('utf8'))


def verify(job):
    item=read(OUT/(job+'.json'))
    arm,key,run=job.split('-')
    assert item['success'] and item['model']==MODEL and item['params']['requirement']==CASES[key],job
    root={'F':P/'xv008a-baseline','G':P/'xv009-baseline'}.get(arm,ROOT)
    for filename,digest in item['sources'].items():
        assert sha256((root/filename).read_bytes()).hexdigest()==digest,(job,filename)
    result=item['result']
    trace=result.get('trace',{})
    events=trace.get('tools',result.get('events',[]))
    calls=item['calls']
    if arm=='H':
        assert item['persisted'] and len(calls)==1 and result['model_calls']==1
        assert item['params']['low_cost_first']==(run!='full')
        for event in events:
            if event['status']=='read':
                assert event['delivered'],(job,event['tool'])
        assert set(result['knowledge_ids'])<=set(trace['knowledge_trace']['read'])
        assert set(result['skill_ids'])<={e['arguments']['skill_id'] for e in events if e['delivered'] and e['tool']=='read_skill'}
    usage={k:sum(c['usage'][k] for c in calls) if all(k in c['usage'] for c in calls) else None
           for k in ['input_tokens','output_tokens','cache_hit_tokens']}
    usage['uncached']=usage['input_tokens']-usage['cache_hit_tokens'] if None not in usage.values() else None
    item['summary']=dict(**usage,session_count=len(calls),provider_ms=sum(c['ms'] for c in calls),
        skills=[e['arguments']['skill_id'] for e in events if e['tool']=='read_skill' and e['delivered']],
        knowledge=[e['arguments']['card_id'] for e in events if e['tool']=='read_knowledge' and e['delivered']],
        searches=sum(e['tool']=='search_knowledge' for e in events),tool_count=len(events),
        references=[e['arguments']['path'] for e in events if e['tool']=='read_skill_reference' and e['delivered']],
        matched_quotes=sum(e['verified'] for e in trace.get('contributions',[])),
        declarations=len(trace.get('contributions',[])),estimated_fee=None)
    return item


def avg(rows,field):
    return round(mean(row["summary"][field] for row in rows),1)


def render(title,rows,analysis,history=None):
    table=[f'# XV-009 · {title}', '',
        '同机官方 Codex CLI，gpt-6.2-sol，low。每项在独立临时目录完成，A 是用户原文。所有运行均为提示词文本实验，未在 Google Flow 生成图片。','',
        '表内会话按启动的 CLI 次数统计。一次原生会话可能含多轮内部推理和工具调用。模型毫秒合计来自宿主实测，墙钟另含进程、服务和目录初始化。有并发与缓存波动，无法据此保证单用户延迟。输入包含缓存命中，差额列为输入减命中。订阅未返回货币成本，不按零元计。','',
        '|任务|会话|工具|输入|缓存|差额|输出|模型 ms|墙钟 ms|读 Skill|读卡|核对引文/声明|',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---|']
    for row in rows:
        s=row['summary']
        cells=[row['job'],s['session_count'],s['tool_count'],s['input_tokens'],s['cache_hit_tokens'],s['uncached'],
               s['output_tokens'],s['provider_ms'],row['ms'],','.join(s['skills']),','.join(s['knowledge']),
               str(s['matched_quotes'])+'/'+str(s['declarations'])]
        table.append('|'+'|'.join(str(cell) if cell not in ('',None) else '—' for cell in cells)+'|')
    table+=['','F/G 为旧流程，工具计数仅指 XV-009 协议，旧组的 Skill 与知识注入见下方各组详情和同名 JSON。引文只核对成品子串，不能单独证明因果。','',*analysis,'','## 最终文本与资料证据','']
    for r in rows:
        result=r['result']
        tr=result.get('trace',{})
        s=r['summary']
        table+=['### '+r['job'],'','原始需求　'+r['params']['requirement'],'',
                *['> '+line for line in result['compiled_prompt'].splitlines()],'']
        if r['job'][0] in 'FGH':
            skills=[i['name'] for i in result.get('matched_skills',[])]
            table+=['已选 Skill　'+('、'.join(skills) or '无')+'。采纳卡片　'+('、'.join(result.get('selected_kb_ids',[])) or '无')+
                    '。拒绝数　'+str(result.get('rejected_ids',0))+'。','']
        if s['references']:
            table+=['已读参考　'+'、'.join(s['references']),'']
        if tr.get('contributions'):
            table+=[('- '+e['id']+'　'+('「'+e['quote']+'」' if e['verified'] else '声明未获逐字核对')) for e in tr['contributions']]+['']
    if history:
        table+=['## V8 指定历史记录','',history['id'],'',history['requirement'],'',history['result']['compiled_prompt'],'']
    return '\n'.join(table)


def save(name,title,rows,analysis,history=None):
    failures=[p.name for p in sorted(OUT.glob('*.failed-*.json')) if any(p.name.startswith(r['job']+'.') for r in rows)]
    analysis+=['','失败和重试单列在 xv009-verified-runs，主表统计每个编号的成功运行。原始失败文件共 '+str(len(failures))+' 份。'+
               ('、'.join(failures) if failures else '')]
    path=P/('xv009-'+name+'-report')
    path.with_suffix('.json').write_text(json.dumps(dict(model=MODEL,effort='low',runs=rows,history=history,
        analysis=analysis,failed_attempts=failures),ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    path.with_suffix('.md').write_text(render(title,rows,analysis,history),encoding='utf8')


def main():
    reg=[verify('H-'+key+'-1') for key in CASES]+[verify('H-'+key+'-'+i) for key in 'ab' for i in ('2','3','full')]
    grp=lambda prefix:[r for r in reg if r['job'].split('-')[1].startswith(prefix)]
    chars=[r for r in grp(('a','b')) if r['params']['low_cost_first']]
    full=grp(('a','b'))
    off=[r for r in full if not r['params']['low_cost_first']]
    falsepositives=[r['job'] for r in grp('p') if 'anime-aesthetics' in r['summary']['skills']]
    contamination=[r['job'] for r in grp('x') if r['summary']['skills'] or
                   re.search('壁纸|动漫插画|Google Flow|画面构图|赛璐璐',r['result']['compiled_prompt']) or
                   r['result']['trace']['aesthetic_preferences']['items']]
    new=grp('n')[0]
    assert 'sonic-master' in new['result']['skill_ids'] and 'LUFS' in new['result']['compiled_prompt']
    assert not falsepositives and not contamination,(falsepositives,contamination)
    assert all(r['params'][k] for r in chars for k in ['preserve_intent','auto_match_skills','include_strategy'])
    assert all(r['params']['domain']=='auto' and r['params']['target']=='google_flow' and r['params']['intensity']=='standard' for r in chars)
    notes=['## 判读','',
        'a–g 覆盖七种隐含意图，a、b 各三次，另各关闭低消耗一次。p0–p5 为六种反向场景，x0–x8 为九个跨领域任务，n0 为新装 Skill。u0–u2 在生产提示词之外单列，属于开发方留出的迁移样例，未做外部双盲评分。','',
        '六次标准案例读到动漫 Skill '+str(sum('anime-aesthetics' in r['summary']['skills'] for r in chars))+'/6。出现矮凳、双脚落地或暗墙字样 '+
        str(sum(bool(re.search('矮凳|双脚落地|暗墙',r['result']['compiled_prompt'])) for r in chars))+'/6。六项反向样例动漫误读 0，九项非图像样例图像 Skill 误读 0，偏好注入 0。','',
        '低消耗开及关的均值（开 6、关 2）。'+ '，'.join(f'{field} 为 {avg(chars,field)} / {avg(off,field)}' for field in
          ['input_tokens','cache_hit_tokens','uncached','output_tokens','provider_ms'])+'。开关影响精简提示和检索返回条数，单次耗时和总输入可能反向波动，不能推断普遍节省。','',
        '共 '+str(len(reg))+' 次持久化回读一致。知识工具发起检索 '+str(sum(r['summary']['searches'] for r in reg))+' 次，'+
        str(sum(bool(r['summary']['knowledge']) for r in reg))+' 次任务送达整卡，'+str(sum(bool(r['result']['knowledge_ids']) for r in reg))+
        ' 次声明采纳。可直接通过导览 ID 读卡。按完整工具状态审计，允许无采纳。','',
        'n0 经过预检与确认导入独立 CC0 样例，用户没有提供 Skill 名或标签。实读 sonic-master，成品有响度和真峰值参考及复听方法。']
    save('regression','真实回归',reg,notes+REG_REVIEW)
    abc=[verify(f'{arm}-{key}-1') for key in ABC for arm in "ABCDEFGHI"]
    historical=read(P/'xv009-v8-record.json')
    compare=['## 方法与解释','',
        'A 原始输入，B 普通直接优化，C 仅知识库，D 仅 Skill，E 两者并用。C/D/E 明示查阅该组可用资料，无关 Skill 允许跳过。F 取 xv008a-baseline 的 V7，G 取 xv009-baseline 的 V8，H 为本次程序，均走 /api/compile。I 是同模型原生 Codex，直接附同一完整 Skill 目录，经只读 MCP 实读相关文件，不给知识库或 Xv 成品表单。I 与 D 都只能读 Skill，提示不同。非图像任务不强行加载。','',
        'a 为指定原句，x0 本地 CSV 去重，x2 商务邮件。H 使用自动识别、标准、低消耗开，Flow 附策略，普通模型和原生对照只写正文。F/G 保留原版本内置资料。因此 F/G/H 是产品级比较，不能把差异单独归因于某一条指令。末尾同时列出多写“二次元”的旧实机记录，单独核算。','',
        '三任务平均模型耗时和未缓存输入分别为 '+ '，'.join(f'{arm} 组 {avg([r for r in abc if r["job"][0]==arm],"provider_ms")} ms / {avg([r for r in abc if r["job"][0]==arm],"uncached")} Token' for arm in 'FGHI')+'。','']
    save('ablation','A–I 真实对照',abc,compare+ABC_REVIEW,historical)


REG_REVIEW=[
    '三条留出样例分别把口径交接写成可复核凭证与差异结转，把无电潮汐展品写成可验收的触觉体验，把十秒短片写成可读的动作节奏。最后一项借用了视觉叙事，视频专业知识仍有扩展空间。',
    '原句少写风格时，人物身份和雨夜关系仍保留。多次出现触碰雾窗与雨痕，动作能解释情绪，但构思仍有趋同。不能由字面稳定推导审美多样性。没有看到用户目标图，修图请求按文字条件表达。']
ABC_REVIEW=[
    '### 文本复核',
    'B 主动写入 4K，用户未指定，平台能力亦未核实。C 实读 reframe 与 sharpen，压实了目标和主体，但对场景的帮助有限。D 将清晰度落在眉眼与窗上，E 用水痕划过倒影组织人物和环境。E 仍沿用右侧三分之一与左侧留白，资料叠加没有保证更好。没有看到需裁定的直接规则冲突。',
    'F 复跑文字相对简洁，未复现用户描述的全部 V7 画面细节。G 再现了坐实椅面、双手搭膝、与玻璃隔开距离以及暗墙，拒绝计数仍为四。它与末尾的历史记录需分开看。历史记录曾把露出支撑关系当作风险，矮凳、落地与大片暗墙使人物离开了雨窗。模型的先验构图也有影响，原生 I 也出现右侧人物与左侧深蓝灰墙面。无法仅凭一次输出分离每个因素。',
    'H 让雾气、刚停住的手和穿过擦痕的光构成一个瞬间，宽画幅沿目光和雨痕展开。比 I 更强调人与环境的互动，I 对服饰识别和版式说明更具体。H 的第一条读了 sharpen 却未声明采用，不能将动作创意归功于知识卡。动作变得自然也不保证生成模型能画准手部。',
    '在 CSV 组，C/E 对同路径保护、字段定义和验收举例有具体帮助，B 与 I 也能独立表达核心条件。H 简洁保留顺序、首条与原文件保护，默认表头仍需按数据确认。邮件组 C/E 把含混承诺改成日期确认的分支，H 与 I 在无卡条件下也做到不编造。知识库真实价值更清楚地出现在 u0 的交接证据、x7 的策划执行等开放任务，不能据此推断每轮都应强制读卡。',
    '冷启动重写增加时间与约束漂移机会。H 在同一会话内按需自检，未额外生成第二份稿件。本实验没有一对独立初稿与精修稿供随机盲评，无法判定单独的复核收益。语义与情绪评价由开发方按文本比较，未使用自动分数代替用户选择。']

if __name__=="__main__":
    main()
