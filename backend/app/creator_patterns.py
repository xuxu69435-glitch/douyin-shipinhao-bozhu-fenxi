"""Group related labels for navigation without changing original evidence or authorship."""
import re
import unicodedata
from collections import defaultdict

# Conservative concepts. Ambiguous combinations stay separate; uncatalogued labels
# can still group by exact name or strongly overlapping word / character bigrams.
DOMAINS = {
    "数码外设": "外设|键盘|鼠标|键帽|客制化轴体|游戏手柄",
    "数码影像": "摄影器材|相机器材|镜头评测|相机测评",
    "美食烹饪": "烹饪|菜谱|家常菜|美食制作|美食教程|料理教学",
    "旅行出游": "旅游|旅行|出游", "人工智能": r"人工智能|大语言模型|(?<![a-z])ai(?![a-z])",
}
TOPICS = {
    "灯光效果": "灯效|灯光效果|灯光模式|背光模式|灯光展示",
    "键盘改装": "键盘改造|键盘改装|改装键盘|键盘客制化|客制化键盘",
    "键盘布局": "配列|键盘布局|键位布局", "按键手感": "按键手感|敲击手感|轴体手感",
    "鼠标传感器": "鼠标传感器|鼠标引擎", "价格对比": "价格对比|比价|价格比较",
    "食材处理": "食材处理|食材准备|备菜", "路线规划": "旅行路线|旅游路线|路线规划|行程规划",
}
SUFFIX = re.compile(r"(?:演示|展示|分享|介绍|解析|讲解|实测|测评|评测|体验|对比|教程)$")


def _features(label):
    value = re.sub(r"[^\w]+", "", unicodedata.normalize("NFKC", label).casefold())
    stem = SUFFIX.sub("", value)
    if len(stem) >= 3:
        value = stem
    grams = {value[i:i+2] for i in range(len(value)-1)}
    return value, grams, re.findall(r"\d+", value)


def _similar(a, b):
    if not a[0] or not b[0] or a[2] != b[2]:
        return False
    return a[0] == b[0] or (len(a[1] & b[1]) >= 3 and
        2 * len(a[1] & b[1]) >= .78 * (len(a[1]) + len(b[1])))


def group_labels(works, concepts, total):
    """works[label][video_id] = references. Count each work once per group."""
    clusters, candidates = defaultdict(list), []
    for label in sorted(works, key=lambda x: (-len(works[x]), len(x), x)):
        matches = [key for key, pattern in concepts.items() if re.search(pattern, label, re.I)]
        if len(matches) == 1:
            clusters[matches[0]].append(label)
            continue
        features = _features(label)
        for name, members in candidates:
            if all(_similar(features, old) for old in members):
                members.append(features)
                clusters[name].append(label)
                break
        else:
            candidates.append((label, [features]))
            clusters[label].append(label)
    rows = []
    for name, labels in clusters.items():
        refs = {}
        for label in labels:
            for vid, evidence in works[label].items():
                if vid not in refs or not refs[vid]:
                    refs[vid] = evidence[:1]
        count = len(refs)
        evidence = [item for vid in sorted(refs) for item in refs[vid]]
        rows.append(dict(name=name, labels=labels, count=count, percentage=round(count*100/total, 2),
                         evidence=evidence, supported_works=len(evidence)))
    return sorted(rows, key=lambda x: (-x["count"], -x["supported_works"], x["name"]))


def profile_summary(domains, topics, formats, total):
    lines = []
    for prefix, rows in (("内容方向", domains), ("常见形式", formats), ("反复出现的选题", topics)):
        names = [f"{x['name']}（{x['count']}/{total}）" for x in rows if x["count"] >= 2][:2]
        if names:
            lines.append(prefix + "包括" + "、".join(names))
    return "。".join(lines) + "。" if lines else "样本中暂未发现重复的内容方向、形式或选题，可逐条查看作品。"
