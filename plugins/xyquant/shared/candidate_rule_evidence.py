"""Verify executed candidate rules independently of the optional redacted audit.

This checks agreement between local artefacts, not external signatures, market data
accuracy or vendor timing. Older unbound artefacts cannot certify a report rule.
"""
from collections import Counter, defaultdict
from datetime import date
import hashlib
from math import isclose, isfinite
import operator

from .candidate_evidence import csv_rows, object_json, verified_text, validate_dates

RECEIPT = "rule_execution.json"
OPS = {"gt": operator.gt, "ge": operator.ge, "lt": operator.lt, "le": operator.le,
       ">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le,
       "==": operator.eq, "!=": operator.ne}


def execution_record(meta, grids=None):
    shared = {k: meta.get(k) for k in ("source", "rules", "security_scope", "date_axis", "as_of", "mode", "filter_pool", "prior_candidates")}
    if meta['source'] == 'stock-similarity':
        shared.update({k: meta[k] for k in ('target_code','original_pool','input_provenance','feature_order')})
        shared['tie_policy'] = 'distance_rounded_12_competition_rank_stock_code_ascending_hard_k'
    else:
        shared.update({k: meta[k] for k in ('factor_definitions','factor_sources','calendar','original_pool','industry','read_start','read_end')})
        shared['grids'] = grids
    return {"schema": "xyquant-rule-execution-v1", **shared}


def _csv(meta, name, path, fields):
    entry = meta.get('files', {}).get(name)
    if entry is None:
        # Present but unbound is a broken bundle; genuinely absent is legacy/unknown.
        try:
            p = path(name)
        except FileNotFoundError:
            return None
        if p.exists():
            raise ValueError('候选伴随证据存在但缺少 SHA256 绑定')
        return None
    expected = entry.get('sha256') if isinstance(entry,dict) else entry

    def rows():
        digest = hashlib.sha256()
        with path(name).open('rb') as stream:
            def lines():
                for i, line in enumerate(stream):
                    digest.update(line)
                    yield line.decode('utf-8-sig' if i == 0 else 'utf-8')
            yield from csv_rows(lines(),fields)
        if expected != digest.hexdigest():
            raise ValueError('候选伴随证据 SHA256 不符')
    return rows()


def _value(s):
    if s == '':
        return None
    v = float(s)
    if not isfinite(v):
        raise ValueError('规则伴随数值不合法')
    return v


def _equal(a,b):
    return a is b if a is None or b is None else isclose(a,b,rel_tol=1e-11,abs_tol=1e-13)


def _sim(meta, rows, path, has_receipt):
    audit_fields = ('date','stock_code','selected','reason','rank','distance','coverage','shortlisted','condition_result',
                    'effective_features','distance_weight_divisor','matched_weight_sum','eligible_weight_sum')
    feature_fields = ('date','stock_code','factor','role','stock_value','target_value','conditions','stock_scaled',
                      'target_scaled','scaled_difference','effective_weight','contribution')
    forensics = _csv(meta,'audit.csv',path,(*audit_fields,'cutoff_k') if has_receipt else audit_fields)
    features = _csv(meta,'features.csv',path,(*feature_fields,'comparison_bounds') if has_receipt else feature_fields)
    diagnostics = verified_text(meta,'diagnostics.json',path)
    if forensics is None and features is None and diagnostics is None:
        return False
    rules = meta['rules']
    private = meta.get('visibility') == 'private-local' or meta.get('original_pool', {}).get('private') is True
    weights = rules['weights']
    limit = rules['top_k']
    if type(limit) is not int or not 1 <= limit <= 1000 or rules['condition_stage'] not in ('before_top_k','after_top_k'):
        raise ValueError('近邻上限或过滤时序不合法')
    conditions = defaultdict(list)
    for i,c in enumerate(rules['conditions']):
        if c['op'] not in ('gt','ge','lt','le') or c['rhs'] not in ('constant','target'):
            raise ValueError('相似条件方向或阈值类型无效')
        conditions[c['factor']].append((i,c))
    ranked, audit, entered, tallies = defaultdict(list), {}, set(), defaultdict(Counter)
    for r in forensics if forensics is not None else ():
        key = r['date'], r['stock_code']
        if key in audit or (int(r['selected']),r['reason']) != rows.get(key) or r['shortlisted'] not in ('0','1'):
            raise ValueError('相似候选与逐行规则证据冲突')
        if 'cutoff_k' in r and int(r['cutoff_k']) != limit:
            raise ValueError('Top K 与逐候选实际配置上限冲突')
        dist = _value(r['distance'])
        if dist is not None and dist < 0:
            raise ValueError('相似距离为负')
        short = r['shortlisted'] == '1'
        status = r['condition_result']
        rank = int(r['rank']) if r['rank'] else None
        pass_distance = dist is not None and (rules['max_distance'] is None or dist <= rules['max_distance'])
        rejected_before = rules['condition_stage'] == 'before_top_k' and status != 'pass'
        if (r['reason'] == 'self') != (meta.get('target_code') == key[1]):
            raise ValueError('目标和自排除标识冲突')
        if dist is None:
            if rank is not None or short or int(r['selected']):
                raise ValueError('无距离的候选不能排名或入选')
        elif pass_distance and not rejected_before:
            ranked[key[0]].append((round(dist,12),key[1],rank,short,int(r['selected']),r['reason'],status))
        else:
            reason = 'condition_'+status if rejected_before else 'max_distance'
            if rank is not None or short or int(r['selected']) or r['reason'] != reason:
                raise ValueError('按距离或二次条件拒绝的候选状态冲突')
        fields = tuple(x for x in r['effective_features'].split('|') if x)
        if dist is not None:
            total, effective, divisor, coverage = map(_value,(r['eligible_weight_sum'],r['matched_weight_sum'],r['distance_weight_divisor'],r['coverage']))
            expected = sum(weights[x] for x in fields)
            if (len(set(fields)) != len(fields) or len(fields) < rules['min_match_features'] or not _equal(expected,effective)
                    or total is None or total <= 0 or effective <= 0 or effective > total or not _equal(coverage,effective/total)
                    or coverage + 1e-12 < rules['min_coverage'] or (rules['matching_mode']=='complete' and not _equal(total,effective))
                    or not _equal(divisor, effective if rules['distance_scale']=='normalized_weights' else 1)):
                raise ValueError('相似度共同特征、覆盖或权重证据冲突')
        else:
            divisor = None
        audit[key] = status, r['reason'], dist, set(fields), divisor
        tallies[key[0]]['selected_count'] += int(r['selected'])
        tallies[key[0]]['shortlist_count'] += short
        tallies[key[0]]['distance_eligible_n'] += pass_distance
        if conditions and pass_distance and (rules['condition_stage']=='before_top_k' or short):
            entered.add(key)
            tallies[key[0]]['condition_'+status+'_n'] += 1
    if forensics is not None and audit.keys() != rows.keys():
        raise ValueError('相似逐行证据未覆盖候选')
    for day, items in ranked.items() if not private else ():
        last = None
        items.sort()
        for pos,(dist,code,rank,short,selected,why,status) in enumerate(items,1):
            if dist != last:
                expected_rank = pos
                last = dist
            picked = pos <= limit
            chosen = picked and status == 'pass'
            tied = not picked and dist == items[limit-1][0]
            reason = ('selected' if chosen else 'condition_'+status) if picked else 'top_k_tie' if tied else 'top_k'
            if (rank,short,bool(selected),why) != (expected_rank,picked,chosen,reason):
                raise ValueError('Top K、近邻排名、并列策略或候选取舍冲突')
            tallies[day]['tied_at_cutoff'] |= tied
    field_sets, totals, states = defaultdict(set), Counter(), defaultdict(dict)
    per_condition = Counter()
    for r in features if features is not None else ():
        key, f = (r['date'],r['stock_code']),r['factor']
        if key not in rows or rows[key][1]=='self' or f in field_sets[key] or f not in set(weights)|conditions.keys():
            raise ValueError('相似特征证据不属于候选或因子范围')
        field_sets[key].add(f)
        if r['role'] != ('match' if f in weights else 'condition'):
            raise ValueError('距离特征和过滤特征角色冲突')
        a, target = _value(r['stock_value']), _value(r['target_value'])
        tags, bounds = [], []
        for i,c in conditions.get(f,()):
            bound = target if c['rhs']=='target' else c['value']
            if c['rhs']=='constant' and (type(bound) not in (int,float) or not isfinite(bound)):
                raise ValueError('相似条件阈值无效')
            label = 'missing' if a is None or bound is None else 'pass' if OPS[c['op']](a,bound) else 'fail'
            tags.append(f"{c['op']}:{c['rhs']}:{label}")
            bounds.append('missing' if bound is None else repr(float(bound)))
            states[key][i] = label
            if key in entered:
                per_condition[key[0],i,label] += 1
        if ';'.join(tags) != r['conditions'] or ('comparison_bounds' in r and ';'.join(bounds) != r['comparison_bounds']):
            raise ValueError('相似条件方向、阈值或比较结果与 features.csv 冲突')
        if key in audit:
            _,_,dist,used,divisor = audit[key]
            w, part = _value(r['effective_weight']), _value(r['contribution'])
            if dist is not None and f in used:
                x,y,delta = map(_value,(r['stock_scaled'],r['target_scaled'],r['scaled_difference']))
                if (a is None or target is None or x is None or y is None or not _equal(delta,x-y)
                        or not _equal(w,weights[f]/divisor) or part is None
                        or (rules['method'] in ('percentile','zscore') and not _equal(part,w*delta**2))):
                    raise ValueError('相似度特征权重、距离或贡献数据冲突')
                totals[key] += part
            elif w is not None or part is not None:
                raise ValueError('未匹配特征不得贡献距离')
    if features is not None:
        fset = set(weights)|conditions.keys()
        for key, (selected,reason) in rows.items():
            if reason == 'self':
                continue
            if field_sets[key] != fset:
                raise ValueError('相似特征证据不完整')
            vals = states[key].values()
            status = 'missing' if 'missing' in vals else 'fail' if 'fail' in vals else 'pass'
            if (selected and status != 'pass') or (key in audit and audit[key][0] != status):
                raise ValueError('入选标志或二次筛选结果与特征证据冲突')
            if key in audit and audit[key][2] is not None:
                dist = audit[key][2]
                expected = dist if rules['method']=='cosine' else dist**2
                if not _equal(max(0,totals[key]),expected):
                    raise ValueError('逐特征贡献与候选距离冲突')
    if diagnostics is not None:
        days = object_json(diagnostics)['dates']
        if [r['date'] for r in days] != meta['date_axis']:
            raise ValueError('相似诊断日期轴冲突')
        if forensics is not None and not private:
            for r in days:
                d = r['date']
                if any(r[k] != tallies[d][k] for k in ('selected_count','shortlist_count','distance_eligible_n','tied_at_cutoff',
                                                        'condition_pass_n','condition_fail_n','condition_missing_n')):
                    raise ValueError('诊断计数与实际排名或近邻筛选冲突')
                if features is not None:
                    outcomes = [dict(ordinal=i+1,**{k:per_condition[d,i,k] for k in ('pass','fail','missing')}) for i in range(len(rules['conditions']))]
                    if outcomes != r['condition_outcomes']:
                        raise ValueError('诊断二次条件计数与特征证据冲突')
    return not private and forensics is not None and features is not None and diagnostics is not None


def _change(meta, rows, path, grids):
    efields = ('date','stock_code','rule_id','outcome','factor','window','periods','previous_date','metric','metric_value','op','threshold')
    events = _csv(meta,'events.csv',path,efields)
    recorded = meta.get('rows',{}).get('candidates')
    if recorded is not None and (type(recorded) is not int or recorded != len(rows)):
        raise ValueError('因子变化候选总行数与 CSV 冲突')
    if events is None:
        return False
    rules = {r['id']:r for r in meta['rules']}
    metrics = _csv(meta,'metrics.csv',path,('date','stock_code','factor','window','periods','previous_date','value','previous_value','lower_bound_streak',
                                          *(r['metric'] for r in rules.values())))
    positions = {w:{d:i for i,d in enumerate(axis)} for w,axis in (grids or {}).items()}
    if grids is not None:
        if set(grids) != {'trading','month_end'}:
            raise ValueError('回看交易日历证据缺少所需日历')
        for w,axis in grids.items():
            valid = all(date.fromisoformat(d).isoformat()==d and meta['read_start']<=d<=meta['read_end'] for d in axis)
            if not valid or sorted(set(axis)) != axis or not set(axis) <= set(grids['trading']):
                raise ValueError('回看日历证据日期不合法')
    lookup, key_rules = {}, defaultdict(dict)
    groups = {(r['factor'],r['window'],r['periods']) for r in rules.values()}
    for r in metrics if metrics is not None else ():
        key = r['date'],r['stock_code']
        combined = *key,r['factor'],r['window'],int(r['periods'])
        if key not in rows or combined in lookup or combined[2:] not in groups:
            raise ValueError('指标明细包含不对应的候选或回看设置')
        lookup[combined] = r
    total = 0
    for r in events:
        total += 1
        key = r['date'],r['stock_code']
        rid, outcome = r['rule_id'],r['outcome']
        rule = rules.get(rid)
        if (key not in rows or rule is None or rid in key_rules[key] or outcome not in ('pass','fail','unknown')
                or any(r[k]!=rule[k] for k in ('factor','window','metric','op')) or int(r['periods']) != rule['periods']
                or _value(r['threshold']) != rule['value']):
            raise ValueError('因子变化比较符、周期或条件事件与主规则冲突')
        day,period = key[0],rule['periods']
        previous = r['previous_date']
        if previous and (date.fromisoformat(previous).isoformat()!=previous or previous>=day):
            raise ValueError('因子变化基期日期无效')
        if grids is not None:
            w = rule['window']
            if day not in positions[w]:
                raise ValueError('事件不在规则规定的交易日历内')
            pos = positions[w][day] - period
            if previous != (grids[w][pos] if pos>=0 else ''):
                raise ValueError('因子变化回看周期与实际基期日期冲突')
        value = _value(r['metric_value'])
        truth = value is not None and OPS[rule['op']](value,rule['value'])
        if metrics is not None:
            parts = lookup.get((*key,rule['factor'],rule['window'],period))
            if parts is None or parts['previous_date'] != previous or not _equal(value,_value(parts[rule['metric']])):
                raise ValueError('事件度量或基期与 metrics.csv 冲突')
            if rule['metric']=='delta':
                a,b = _value(parts['value']),_value(parts['previous_value'])
                if not _equal(value,None if a is None or b is None or not previous else a-b):
                    raise ValueError('EP 或因子变动不是给定当期和基期的原值差')
        known = value is not None
        if known and rule['metric']=='streak':
            if metrics is None:
                known = outcome != 'unknown'  # Legacy left-censor proof unavailable.
            elif parts['lower_bound_streak']=='True':
                op = rule['op']
                known = truth if op in ('>','>=') else not truth if op in ('<','<=') else value > rule['value']
        expected = ('pass' if truth else 'fail') if known else 'unknown'
        if outcome != expected:
            raise ValueError('比较符及度量值与事件命中结果冲突')
        key_rules[key][rid] = outcome
    for key,(selected,reason) in rows.items():
        table = key_rules.get(key,{})
        seen = table.values()
        expected = 'condition_failed' if 'fail' in seen else 'unknown_condition' if 'unknown' in seen else 'all_conditions_pass'
        if table.keys()!=rules.keys() or reason!=expected or selected!=int(expected=='all_conditions_pass'):
            raise ValueError('因子变化候选和逐项条件不一致')
    declared = meta.get('rows',{}).get('events')
    if declared is not None and (type(declared) is not int or declared != total):
        raise ValueError('因子变化事件总行数与 CSV 冲突')
    return metrics is not None and grids is not None


def verify_rules(meta, source, rows, path):
    """Check every available companion. Only fully replayable RC8 executions are reportable."""
    if source not in ('stock-similarity','factor-change'):
        return False
    validate_dates(meta)
    text = verified_text(meta,RECEIPT,path)
    grids = None
    if text is not None:
        record = object_json(text)
        grids = record.get('grids')
        if record != execution_record(meta,grids):
            raise ValueError('候选主规则、日期或输入绑定与执行证据冲突')
    result = _sim(meta,rows,path,text is not None) if source=='stock-similarity' else _change(meta,rows,path,grids)
    return text is not None and result
