"""Read-only library fields and acquisition batches, with explicit provenance.

Field paths organize *saved labels*, not paper titles or scientific conclusions.
Unrecognized labels remain visible rather than being assigned an invented field.
The rules are deliberately local and deterministic: viewing the library never
calls a model, changes Zotero tags, or modifies a reading package.
"""
import hashlib
import json
import re
import unicodedata


VERSION = 'saved-tags-v1'
_WORKFLOW = re.compile(r'^(?:fulltext|verify|data|evidence|scope|selection|publisher|citation|lahs|auto-search|status|priority)[/:>\-]|^(?:状态|等级|证据类型|证据|边界)[-：:>]|^(?:待核验|待阅读|已阅读|未阅读|待下载|已下载|待处理|已处理|family/review)$', re.I)


def normalized(label):
    value = unicodedata.normalize('NFKC', label).strip().casefold()
    value = value.replace('’', "'").replace('–', '-').replace('—', '-')
    value = re.sub(r'^(?:主题|方法|材料)[-：:]|^family/', '', value)
    return re.sub(r'\s+', ' ', value)


# Aliases name concepts actually present in source tags. Broad labels stay at a
# broad node; they never imply a specific structure, technique or application.
_GROUPS = [
    (('材料科学',), 'materials science|材料科学'),
    (('材料科学','复合材料'), 'composite|composites|复合材料|多尺度复合材料'),
    (('材料科学','复合材料','陶瓷基复合材料'), 'cmc|ceramic matrix composites|ceramic matrix composite|陶瓷基复合材料'),
    (('材料科学','复合材料','纤维与多相复合材料'), '碳纤维复合材料|interpenetrating phase composites|biopolymer composite'),
    (('材料科学','金属材料','钛合金'), 'ti64|ti6al4v|ti6al4v alloy|titanium alloys|钛合金材料|lightweight titanium alloy|tc11 titanium alloy'),
    (('材料科学','金属材料','铝合金'), 'alsi10mg|铝合金焊接'),
    (('材料科学','金属材料','高温与功能合金'), 'in718合金|niti|ni3al'),
    (('材料科学','高分子与软材料','聚合物'), 'polymers|pla|shape-memory polymers|shape memory polymer|shape memory polymers|shape memory polymers (smps)|形状记忆聚合物及其复合材料'),
    (('材料科学','高分子与软材料','凝胶与气凝胶'), 'gels and hydrogels|shear thickening gel|aerogel composite'),
    (('物理与功能材料','超材料'), 'metamaterial|metamaterials|超材料|metastructure|超结构|metal metamaterials'),
    (('力学与结构','力学超材料'), 'mechanical metamaterial|mechanical metamaterials|力学超材料|机械超材料'),
    (('力学与结构','胞元与点阵结构'), 'lattice|lattices|lattice structure|lattice structures|lattice material|lattice materials|lattice metamaterials|lattice-based metamaterial|cellular structure|cellular structures|cellular material|cellular materials|cellular solids|cellular medium|点阵结构|点阵材料|晶格结构'),
    (('力学与结构','胞元与点阵结构','拉伸主导结构'), 'stretch-dominated'),
    (('力学与结构','胞元与点阵结构','弯曲主导结构'), 'bending-dominated'),
    (('力学与结构','胞元与点阵结构','桁架与杆系点阵'), 'truss lattice materials|truss lattice structure|strut-based metamaterials|multiple strut-deformation patterns'),
    (('力学与结构','胞元与点阵结构','TPMS 曲面点阵'), 'tpms|tpms gyroid lattice|triply periodic minimal surfaces|triply periodic minimal surface|triply periodic minimal surface (tpms)|triply periodic minimal surfaces (tpms)'),
    (('力学与结构','胞元与点阵结构','蜂窝与泡沫'), 'honeycomb|honeycomb structure|a. honeycomb|foams|foam material|cellular metal foam|convex-concave foams'),
    (('力学与结构','胞元与点阵结构','层级、梯度与无序点阵'), 'hierarchical structure|stochastic lattice|gradient lattice|gradient metamaterials|gradient design|disordered mechanical metamaterials'),
    (('力学与结构','胞元与点阵结构','点阵几何与拓扑'), 'voronoi|microlattice|micro-lattices|kagome lattices|bcc lattice structures|plate lattice|plate lattice metamaterial|crystal sheet lattices|hybrid lattice structures'),
    (('力学与结构','异常变形与可编程结构','负泊松比与拉胀结构'), "auxetic|auxetics|auxetic materials|auxetic structures|auxetic metamaterial|3d auxetic structure|rotating-reentrant metamaterial|negative poisson's ratio|negative poisson's ratios|tunable negative poisson's ratio|拉胀超材料"),
    (('力学与结构','异常变形与可编程结构','手性与扭转耦合'), 'chiral-twist|chiral|chirality|chiral mechanical metamaterial|anti-trichiral|twisting|手性结构|tension-rotation-coupled chain'),
    (('力学与结构','异常变形与可编程结构','稳定性与多稳态'), 'sequential-instability|bistability|bistable/multistable|bistable structures|snap-through|buckling|buckling strength|stability and bifurcation|structural stability|多稳态|双稳态|双稳态特性|弹性突跳|屈曲|compliant bistable/metastable mechanism'),
    (('力学与结构','异常变形与可编程结构','负刚度与恒力'), 'constant-force|negative stiffness|负刚度|负刚度力学超材料|negative compressibility|tunable stiffness|morphable stiffness'),
    (('力学与结构','异常变形与可编程结构','折纸与可重构结构'), 'origami|kirigami|origami mechanical metamaterials|origami/kirigami configurations|curved crease origami|crumpled origami|折纸超材料|可重构|programmable|programmability|可编程性|reconfigurable|shape reconfiguration|shape-reconfigurability|programmable and reconfigurable|programmable pathway'),
    (('力学与结构','能量吸收与动力响应'), '能量累积'),
    (('力学与结构','能量吸收与动力响应','吸能与耗散'), 'energy absorption|specific energy absorption|energy dissipation|energy absorption/dissipation|cyclic energy dissipation|能量吸收|能量耗散|buffer energy absorption|吸能装置'),
    (('力学与结构','能量吸收与动力响应','冲击与防护'), 'conventional-crash|impact loads|impact resistance|impact-resistance|impact response|impact-resistance|impact behaviour|b. impact behavior|blast|drop-weight impact|high-velocity impact|multiple impact|dynamic compression|冲击缓冲|冲击动力学|shock isolation'),
    (('力学与结构','能量吸收与动力响应','振动与弹性波'), 'bandgap|带隙|vibration control|vibration isolation|free vibration|b. vibration|elastic waves|wave propagation|sound absorption|modal parameters'),
    (('力学与结构','损伤、断裂与寿命','损伤演化与失效'), 'damage analysis|damage_failure_service|damage tolerance|damage/life modeling|损伤演化|分散损伤|非局部损伤|损伤局部化|损伤容限|单元失效|胞元失效|级联失效|载荷重分配|failure mode and criterion|multi-scale damage mechanism|brittle to progressive failure'),
    (('力学与结构','损伤、断裂与寿命','寿命预测'), 'life prediction|lifetime prediction|life_prediction'),
    (('力学与结构','损伤、断裂与寿命','疲劳与循环载荷'), 'fatigue|fatigue behavior|fatigue life|fatigue properties|fatigue strength|fatigue life evaluation|fatigue origin|疲劳退化|高周疲劳|循环疲劳|压缩疲劳|疲劳寿命|疲劳预测|累积损伤|疲劳相场|miner|雨流计数|随机载荷|载荷比'),
    (('力学与结构','损伤、断裂与寿命','裂纹与断裂'), '裂纹偏转|裂纹桥联|裂纹屏蔽|晶格屏蔽|裂纹萌生|裂纹扩展|过程区|断裂过程区|断裂性能|断口|crack arresting|crack blunting|fracture resistance|fracture behaviour|fracture morphology|fracture toughness programming|energy release rate|toughness'),
    (('力学与结构','固体与结构力学'), 'mechanical engineering|力学性能|力学特性|mechanical properties|mechanical property|mechanical performance|mechanical behaviour|mechanical response|mechanical characterization|structural properties|structural response|structural materials'),
    (('力学与结构','固体与结构力学','比刚度与比强度'), 'high specific stiffness|high specific strength|specific stiffness|specific strength|比刚度|比强度|高比刚度|高比强度'),
    (('力学与结构','固体与结构力学','梁、壳与夹层结构'), 'curved beam|曲梁|variable-section beam|compensated beam modeling|chained beam constraint model (cbcm)|sandwich structure|sandwich blade|多层板结构|多层多元结构'),
    (('力学与结构','固体与结构力学','本构、均匀化与尺度效应'), 'theory-scaling|constitutive model|homogenization|elastoplastic homogenization|generalized continua|second gradient continua|尺度效应|尺寸效应|特征长度|离散连续耦合|hashin-shtrikman upper bound|suquet bound|scaling|effective properties|变分原理'),
    (('制造与加工','增材制造'), 'additive manufacturing|additive manufacturing (am)|additive manufacturing techniques|3d printing|3d-printing|3d打印|增材制造|rapid manufacturing|dfam'),
    (('制造与加工','增材制造','金属增材制造'), 'laser powder bed fusion|laser power bed fusion|laser powder bed fusion (l-pbf/lb-pbf)|selective laser melting|金属3d打印|wire arc additive manufacturing technology'),
    (('制造与加工','增材制造','粉末烧结'), 'selective laser sintering|selective laser sintering (sls)'),
    (('制造与加工','增材制造','聚合物与 4D 打印'), '4d printing|4d print|4d打印|3d/4d printing|multi-jet fusion additive manufacturing|blended fused deposition modeling'),
    (('制造与加工','工艺与质量','制造缺陷与后处理'), '制造缺陷|表面粗糙度|后处理|heat treatment|imperfection|process monitoring|processing-microstructure-property relationship'),
    (('计算与设计','数值建模','有限元分析'), 'finite element|finite elements|finite element analysis|finite element method|有限元分析|elastoplastic simulations|modal and harmonic analysis ansys'),
    (('计算与设计','数值建模','损伤与多尺度建模'), 'gtn model|theory of critical distance|ased|modeling_monitoring|density functional theory (dft)|热-力耦合本构模型'),
    (('计算与设计','优化设计'), 'optimization|结构设计|优化设计|多目标优化|multi-objective optimization|多尺度优化设计|multiscale design|anisotropic design|anisotropic stiffness design|lightweight design|inverse design'),
    (('计算与设计','优化设计','拓扑与参数优化'), 'topology optimization|topological optimization|拓扑优化|拓扑对比|parametric optimisation|parametric analysis|gradient-based optimization'),
    (('计算与设计','优化设计','演化算法'), 'genetic algorithm|non-dominated sorting genetic algorithm ii'),
    (('计算与设计','智能方法','机器学习与人工智能'), 'machine learning|machine learning (ml)|machine learning-based design|artificial intelligence|artificial intelligence (ai)|artificial intelligence-assisted design|artificial neural network|random forest|bayesian optimization|sequential surrogate modeling'),
    (('计算与设计','智能方法','数字孪生'), '数字孪生'),
    (('计算与设计','统计方法','贝叶斯统计'), 'bayesian statistics'),
    (('实验与测量','全场测量','数字图像与体积相关'), 'dic|dic技术|digital image correlation|digital volume correlation (dvc)|数字图像相关|数字图像相关方法|数字图像相关方法(dic)|数字图像相关技术|数字图像相关法|变形测量|高温变形测量|高温非接触变形测量实验|全场变形|散斑增强|超高温散斑|speckle pattern'),
    (('实验与测量','成像与表征','CT 与显微表征'), 'ct|microct|microtomography|computed tomography|x-ray computed tomography|x-ray tomography|ct扫描|扫描电镜|损伤表征|原位表征|紫外成像|原位测试技术'),
    (('实验与测量','传感与监测','应变与光纤传感'), '薄膜应变计|薄膜应变传感器|电阻应变|光纤光栅|法布里-珀罗光纤传感器|应变灵敏系数|温度-应变测量|电阻漂移率|crack monitoring|dcpd'),
    (('航空与能源','航空发动机','涡轮与转子叶片'), 'low pressure turbine|rotor blade|lpt_rotor_blade_core|cmc lpt rotor blade|涡轮叶片|航空发动机|中介机匣|尾喷管'),
    (('航空与能源','服役环境','高温与环境防护'), 'service environment|service_environment_ebc|ebc and service environment|高温|极端高温|high temperature|refractory|热力耦合|thermal protection/insulation integrated|刚性隔热瓦材料'),
    (('航空与能源','储能与安全','结构电池与电池防护'), 'structural battery|battery safety|internal short circuit'),
    (('物理与功能材料','热学与热管理','热膨胀与热输运'), '热膨胀系数|负热膨胀|零热膨胀|可调热膨胀超材料|热几何稳定性结构|negative thermal expansion|extreme positive and negative thermal expansion|thermal conductivity|heat transfer|热翘曲'),
    (('物理与功能材料','电磁与光学','电磁与光子材料'), '人工电磁超材料单元|photonics and device physics|electronics|science / physics / electromagnetism|science / physics / optics & light'),
    (('生命科学与仿生','生物材料','生物医用多孔材料'), 'biomaterials|porous biomaterials|meta-biomaterials|biomedical application|biomedical applications'),
    (('生命科学与仿生','仿生与机器人','仿生结构与软机器人'), 'bionics|bioinspired materials|bio-inspired architecture|仿生结构|soft robotics|multi-bionic|musculoskeletal biomimetic metamaterials'),
]
_ALIASES = {}
for _path, _labels in _GROUPS:
    for _label in _labels.split('|'):
        _ALIASES.setdefault(normalized(_label), set()).add(_path)


def tag_labels(value):
    """Accept source tag/keyword forms without interpreting ids or scores as tags."""
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (ValueError, TypeError):
            decoded = value
        value = decoded
    if not isinstance(value, list):value = [value]
    for item in value:
        if isinstance(item, dict):item = item.get('tag') or item.get('display_name') or item.get('label') or item.get('name')
        if isinstance(item, str):
            # The source library stores combined research tags with semicolons.
            for label in re.split(r'[;；]', item):
                label = label.strip()
                if label and len(label) <= 300:yield label


def field_paths(label):
    if _WORKFLOW.search(label.strip()):return ()
    # User-authored hierarchical tags retain their explicit hierarchy. A slash
    # alone is not a hierarchy: damage/life modeling is a single source tag.
    parts = tuple(part.strip() for part in re.split(r'\s*(?:>|＞|::)\s*', label))
    if len(parts) in {2,3} and all(parts):return (parts,)
    parts=tuple(part.strip() for part in label.split('/'))
    if len(parts)==3 and all(parts):return (parts,)
    return tuple(sorted(_ALIASES.get(normalized(label), ())))


def _key(prefix, parts):
    return prefix + hashlib.sha256(json.dumps(parts,ensure_ascii=False).encode()).hexdigest()[:18]


def source_projection(db):
    """Only fetch fields needed for organization, never entire record histories."""
    tags=[];batches={};members=[];owned_downloads=set()
    for row in db.execute("""SELECT id,json_extract(data,'$.paper_id') AS paper_id,
            json_extract(data,'$.tags') AS tags,json_extract(data,'$.created_by_job') AS job_id
            FROM records WHERE kind='zotero_items'"""):
        tags.append((row['paper_id'],row['tags'],'zotero',row['id']))
        if row['job_id']:members.append((row['job_id'],row['paper_id']))
    # Explicit provider keywords/subjects are valid labels; provider categories
    # are retained as such rather than presented as author-supplied keywords.
    for row in db.execute("""SELECT id,json_extract(data,'$.tags') AS tags,
            json_extract(data,'$.keywords') AS keywords,json_extract(data,'$.subjects') AS subjects,
            json_extract(data,'$.concepts') AS concepts,json_extract(data,'$.fields_of_study') AS fields_of_study
            FROM papers"""):
        for key in ('tags','keywords','subjects','concepts','fields_of_study'):
            if row[key]:tags.append((row['id'],row[key],'metadata:'+key,row['id']))
    for row in db.execute("""SELECT id,json_extract(data,'$.prompt') AS title,
            json_extract(data,'$.created_at') AS created_at FROM records WHERE kind='reader_expansions'"""):
        batches[row['id']]={**dict(row),'kind':'expansion','title':'扩充 · '+(row['title'] or row['id'])}
    for row in db.execute("""SELECT r.id,j.key AS paper_id,json_extract(j.value,'$.status') AS status,
            json_extract(j.value,'$.identity_status') AS identity_status,
            coalesce(json_extract(j.value,'$.download_job_id'),json_extract(j.value,'$.job_id')) AS job_id
            FROM records r,json_each(r.data,'$.ledger') j WHERE r.kind='reader_expansions'"""):
        if row['job_id']:owned_downloads.add(row['job_id'])
        if row['status']=='success' and row['identity_status']=='verified':members.append((row['id'],row['paper_id']))
    for row in db.execute("""SELECT id,json_extract(data,'$.kind') AS kind,
            json_extract(data,'$.created_at') AS created_at,json_extract(data,'$.params.title') AS title
            FROM records WHERE kind='jobs' AND json_extract(data,'$.kind') IN ('download','zotero_import')"""):
        if row['id'] in owned_downloads:continue
        kind=row['kind'];name='Zotero 导入' if kind=='zotero_import' else '下载'
        batches[row['id']]={**dict(row),'title':row['title'] or name+' · '+row['id'][-8:]}
    for row in db.execute("""SELECT r.id,json_extract(j.value,'$.paper_id') AS paper_id
            FROM records r,json_each(coalesce(json_extract(r.data,'$.result.results'),json_extract(r.data,'$.state.results'),'[]')) j
            WHERE r.kind='jobs' AND json_extract(r.data,'$.kind')='download'
            AND json_extract(j.value,'$.status')='success' AND json_extract(j.value,'$.identity_status')='verified'"""):
        if row['id'] not in owned_downloads:members.append((row['id'],row['paper_id']))
    for row in db.execute("""SELECT id,json_extract(data,'$.paper_id') AS paper_id,
            json_extract(data,'$.created_at') AS created_at FROM records WHERE kind='imports'"""):
        batches[row['id']]={'id':row['id'],'title':'PDF / 阅读包导入 · '+row['id'][-8:],'kind':'import','created_at':row['created_at']}
        members.append((row['id'],row['paper_id']))
    return tags,batches,members


def classify_inventory(papers,tag_rows,batches,members,canonical,reading_labels=None):
    """Populate independent read-only classifications for the selected scope."""
    by_id={p['id']:p for p in papers};saved={pid:{} for pid in by_id}
    for pid,value,source,source_id in tag_rows:
        pid=canonical(pid)
        if pid not in saved:continue
        for label in tag_labels(value):
            if _WORKFLOW.search(label):continue
            saved[pid][(label,source,source_id)]={'label':label,'source':source,'source_id':source_id}
    fields={};field_members={};batch_members={};assigned={pid:set() for pid in by_id}
    for batch_id,pid in members:
        pid=canonical(pid)
        if pid in by_id and batch_id in batches:
            assigned[pid].add(batch_id);batch_members.setdefault(batch_id,set()).add(pid)
    for pid,paper in by_id.items():
        labels=sorted(saved[pid].values(),key=lambda x:(x['label'].casefold(),x['source'],x['source_id']))
        # Source/user tags take precedence. Reading-derived labels fill only a
        # missing field assignment and never replace or rewrite saved labels.
        if reading_labels and not any(field_paths(tag['label']) for tag in labels):
            labels.extend(tag for tag in reading_labels.get(pid,()) if tag.get('source')=='reading' and field_paths(tag.get('label','')))
        evidence=[];leaf_ids=set();unmapped=[]
        for tag in labels:
            paths=field_paths(tag['label'])
            if not paths:unmapped.append(tag)
            for path in paths:
                parent=None
                for level,title in enumerate(path,1):
                    field_id=_key('field:',path[:level])
                    fields[field_id]={'id':field_id,'parent_id':parent,'title':title,'level':level,
                        'description':'根据已保存研究标签归并；具体归属可查看原始标签。','origin':'saved_tag'}
                    field_members.setdefault(field_id,set()).add(pid);parent=field_id
                leaf_ids.add(parent);evidence.append({**{key:value for key,value in tag.items() if key!='label'},
                    'field_id':parent,'tag':tag['label'],'path':list(path)})
        paper.update(tags=labels,unmapped_tags=unmapped,field_ids=sorted(leaf_ids),
            field_evidence=evidence,batch_ids=sorted(assigned[pid]))
    fields=sorted(({**f,'count':len(field_members[key])} for key,f in fields.items()),key=lambda f:(f['level'],f['title'],f['id']))
    batches=sorted(({**batches[key],'count':len(ids)} for key,ids in batch_members.items()),key=lambda b:(b.get('created_at') or '',b['id']),reverse=True)
    field_count=sum(bool(p['field_ids']) for p in papers);batch_count=sum(bool(p['batch_ids']) for p in papers)
    return {'fields':fields,'batches':batches,'classification_version':VERSION,
        'reading_supplementation':{'policy':'only_without_mapped_saved_tags',
            'paper_count':sum(any(t['source']=='reading' for t in p['tags']) for p in papers),
            'tag_count':sum(t['source']=='reading' for p in papers for t in p['tags'])},
        'classification_counts':{'fields':{'classified':field_count,'unclassified':len(papers)-field_count,
            'without_tags':sum(not p['tags'] for p in papers),'unmapped':sum(bool(p['unmapped_tags']) for p in papers)},
            'batches':{'classified':batch_count,'unclassified':len(papers)-batch_count}}}


def filter_papers(papers,fields,field='',batch=''):
    """Shared tree/list semantics; descendants and paper identity are sets."""
    wanted={field}
    if field and field!='unclassified':
        children={}
        for node in fields:children.setdefault(node.get('parent_id'),[]).append(node['id'])
        todo=[field]
        while todo:
            for child in children.get(todo.pop(),[]):
                if child not in wanted:wanted.add(child);todo.append(child)
    return {p['id'] for p in papers
        if (not field or (not p['field_ids'] if field=='unclassified' else bool(set(p['field_ids'])&wanted)))
        and (not batch or (not p['batch_ids'] if batch=='unclassified' else batch in p['batch_ids']))}
