"""One record per row. Validate against the original objects, never against edited text."""  # 核对写出前的语义对象，避免把改过的表当参考。

import csv  # 负责逗号、引号和换行转义。
import math  # 拒绝不能作为普通数字交付的无穷和非数值。

from common import CSV, contract, require, strict_json  # 导入同一套字段、异常和读取规则。

NA = "NA"  # 约定缺值的可见写法。
HEADER = contract()["write"]["columns"]  # 字段及顺序由固定契约给出。
LABELS = HEADER[12:33]  # 零基切片对应第 13 至 33 列。
FIELDS = HEADER[:12] + ["weighted_scores"] + HEADER[33:]  # 内存用一个列表容纳 21 个类别分数。


# 用途　统一浮点文本且不损失精度
# 参数　value 为待转换值
# 返回与影响　十进制字符串或 NA
# 上下游　format_row → number → CSV 数值栏
# 例子与预期　number(-0.0) 得到 '0'，number(0.30000000000000004) 保留末尾 4。
def number(value):  # 统一浮点文本且不损失精度。
    if value is None:  # 先拦截不适用的值。
        return NA  # 保留与零分的区别。
    x = float(value)  # 按双精度浮点数决定文本。
    require(math.isfinite(x), "Expected a finite value or null")  # 无穷和非数值表明上游对象不合规。
    if x == 0:  # 正零与负零相等。
        return "0"  # 统一零的拼写。
    return repr(x).removesuffix(".0")  # 保留回读所需的有效位，不补整数字尾。


# 用途　区分不适用、已知空、已有证据
# 参数　values 为待写出列表，labels 为是否校验标签
# 返回与影响　半角分号连接的字符串
# 上下游　validate_record 或 format_row → 列表检查 → 文本
# 例子与预期　_list([]) 得到空串，_list(None) 得到 NA。
def _list(values, labels=True):  # 区分不适用、已知空、已有证据。
    if values is None:  # 未知列表没有可枚举的成员。
        return NA  # 不将未知混同于空列表。
    require(isinstance(values, list) and len(set(values)) == len(values), "Invalid list")  # 避免重复标签虚增计数。
    if labels:  # 失败单位名不受类别词表限制。
        require([x for x in LABELS if x in values] == values, "Invalid label order")  # 按固定词表筛选应恰好重建原序。
    return ";".join(values)  # 空列表自然得到空字段。


# 用途　核查一条记录的身份与状态能否共同成立
# 参数　r 为待验证对象，index 为预期行号，mode 为运行模式
# 返回与影响　成功无返回值，矛盾时抛出错误
# 上下游　写出或回读 → 检查 → 允许继续或拒绝
# 例子与预期　把首条对象的 row_index 改成 1，再用 index=0 校验，应在格式化前拒绝。
def validate_record(r, index, mode):  # 核查一条记录的身份与状态能否共同成立。
    require(  # 先把身份与结构作为一组约束。
        set(r) == set(FIELDS) and r["row_index"] == index and r["length_mode"] == mode,  # 检查字段全集、原始行号和本次模式。
        "Record fields, order or mode",  # 提示优先排查行序是否移动。
    )  # 身份不同禁止逐列写值。
    status = r["status"]  # 读取原始记录级结论。
    require(status in ("predicted", "skipped", "unscoreable", "incomplete", "failed"), "Bad status")  # 限定五种终态，排除单位内部状态。
    length = r["length_bp"]  # 长度可能确实未知。
    require(  # 联合判断缺值权限和整数边界。
        (length is None and status == "skipped") or (type(length) is int and length >= 0),  # 已知空序列是 0，未知只允许用于跳过。
        "Bad length",  # 拒绝负数及布尔值。
    )  # 已知长度才能解释后续评分。
    require(isinstance(r["record_id"], str) and isinstance(r["header"], str), "Original text")  # 原 ID 和标题按文本原样保留。
    require(isinstance(r["reason"], str) and ";" not in r["reason"], "Expected one reason")  # 一条只交付一个主因。
    require(isinstance(r["failed_unit_ids"], list), "Failure list")  # 空的失败列表也必须显式给出。
    fields = (r["gate_pass"], r["result"], r["predicted_label_count"])  # 将门控、正式文本、命中数绑定检查。
    if status == "predicted":  # 只有可判定的记录有三项结论。
        gate, result, count = fields  # 区分是否过门与过门后有无命中。
        require(gate in (0, 1) and type(count) is int and type(result) is str, "Invalid decision")  # 排除未知门控和文本计数混用。
        hits = [] if result == "Inc Unclassified" else result.split(";")  # 正式无命中是空集合。
        require(count == len(hits) and (not hits or gate == 1), "Formal label count")  # 多标签计数必须准确，有命中必须过门。
        _list(hits)  # 禁止重复和乱序的正式标签。
    else:  # 其余四种状态均不能作正式判断。
        require(fields == (None, None, None), "No final decision expected")  # 缺值不可用零和未分类来代替。
    scores = r["weighted_scores"]  # 取内存中的单个分数向量。
    if mode == "weighted" and status == "predicted" and r["gate_pass"]:  # 只为完整且过门的加权记录保留这组分数。
        require(  # 检查向量的容器、长度和范围。
            isinstance(scores, list)  # 便于和 JSON 数组双向对照。
            and len(scores) == 21  # 每类都要保留位置。
            and all(isinstance(v, (int, float)) and 0 <= v <= 1 + 1e-12 for v in scores),  # 上界仅容许浮点累加误差。
            "Weighted score width/range",  # 不接受裁剪后的无效值。
        )  # 该向量将展开为连续 21 列。
    else:  # 整条模式或未过门时无此分数。
        require(scores is None, "Unexpected scores")  # 全零向量也不能代替不适用。
    cand, partial, support = (r[k] for k in HEADER[-3:])  # 最后三列独立于正式命中。
    if mode == "direct":  # 整条模式没有片段级证据。
        require(all(r[k] is None for k in HEADER[6:9] + HEADER[-3:]), "Direct has weighted values")  # 确认额外统计项均保持未知。
    else:  # 加权模式检查片段与证据。
        require(type(r["fragment_count"]) is int and r["fragment_count"] >= 0, "Fragment count")  # 片段数记录实际规划规模。
        if status == "predicted":  # 全长判断已经完成。
            require(isinstance(cand, list) and partial == [], "Complete evidence")  # 候选可为空，不完整证据必须为空列表。
            reason = (  # 根据门控和候选推导原因。
                (  # 先区分候选未进入正式结果的原因。
                    "below_full_length_label_threshold"  # 已过门但未达全长阈值。
                    if r["gate_pass"]  # 取本次全长门控。
                    else "full_length_gate_rejected"  # 门未通过仍可留存局部候选。
                )  # 两种候选原因互斥。
                if cand  # 至少一项候选才需要解释。
                else ""  # 无候选保留空文本。
            )  # 结束候选原因推导。
            require(support == reason and not set(cand).intersection(hits), "Candidate evidence")  # 候选与正式标签不能重复计数。
            require(  # 再核对两项长度加权汇总值。
                all(type(r[k]) in (int, float) and 0 <= r[k] <= 1 + 1e-12 for k in HEADER[7:9]),  # 第 8 与第 9 列都须为有效数值。
                "Weighted summaries",  # 定位加权比例异常。
            )  # 不根据屏幕显示精度放宽判断。
        elif status == "incomplete":  # 有局部信息但不能形成完整结论。
            require(cand is None and support == "full_length_incomplete", "Partial evidence")  # 候选列留空值，原因标识全长不完整。
        else:  # 其余状态没有可用片段结论。
            require(  # 检验不可评价的记录。
                cand is None and partial is None and support == "", "Unexpected fragment support"  # 两证据栏未知，原因栏留空文本。
            )  # 结束加权字段的联合检查。


# 用途　把 18 个逻辑字段展开成固定的 38 个单元格
# 参数　row 为当前行
# 返回与影响　38 个字符串组成的列表
# 上下游　publish_csv、validate_rows → 同一序列化规则
# 例子与预期　取 direct 的首条记录调用，切片 [12:33] 均为 'NA'。
def format_row(row):  # 把 18 个逻辑字段展开成固定的 38 个单元格。
    first = []  # 从列顺序而非字典插入顺序组装。
    for name in HEADER[:12]:  # 先取身份至正式计数的 12 列。
        value = row[name]  # 按列名查相应对象。
        if name in HEADER[7:9]:  # 第 8、9 列需要精确回读。
            first.append(number(value))  # 不在输出时截断有效数字。
        else:  # 其余列是文本或整数。
            first.append(NA if value is None else str(value))  # 保留用户写下的原文和已知零。
    scores = row["weighted_scores"] if row["weighted_scores"] is not None else [None] * 21  # 无向量时仍留齐 21 个位置。
    reason = row["fragment_support_reason"]  # 取出最后一个片段解释字段。
    return (  # 串接三部分形成一行。
        first  # 保留前 12 列。
        + [number(v) for v in scores]  # 按标签固定次序展开分数。
        + [  # 最后 5 列交付异常和辅助证据。
            row["reason"],  # 主要原因与支持理由分开。
            _list(row["failed_unit_ids"], False),  # 单位编号无需按类别排序。
            _list(row["candidate_labels"]),  # 记录未计入正式结果的候选。
            _list(row["incomplete_fragment_labels"]),  # 记录不完整时的局部线索。
            NA if reason is None else reason,  # 空原因与原因不适用分开。
        ]  # 至此共 38 列。
    )  # 交给标准库转义和写入。


# 用途　依次解出可信明细
# 参数　path 指向已存在、可读的 UTF-8 JSONL 明细文件 record_results.jsonl，每行一个记录对象。调用方先核来源与摘要，本函数逐行解析。
# 返回与影响　逐条产生字典的迭代器
# 上下游　核过摘要的 JSONL → trusted_records → 写出或重读
# 例子与预期　两条合法 JSON 行依次得到两个对象，坏 JSON 行报 20。
def records_from_json(path):  # 依次解出可信明细。
    with path.open(encoding="utf8") as fh:  # 独立打开，允许回读时再次取流。
        for line in fh:  # 一行对应原始记录而非单位。
            try:  # 在当前行定位格式异常。
                yield strict_json(line)  # 严格读取，避免接受非标准数。
            except ValueError as exc:  # 捕获本行语法或常量错误。
                from common import Error  # 只在失败分支构造业务异常。

                raise Error(20, "Invalid JSONL") from exc  # 保留原因链，交给入口报告损坏。


# 用途　把文件与第二遍对象逐行比对
# 参数　path 指向已经写完并可回读的 CSV 主表，要求 UTF-8 BOM、逗号分隔和 38 列。expected 提供按原序生成的参考记录，count 为预期行数，mode 为本次模式。
# 返回与影响　成功无返回值，发现损失立即报错
# 上下游　publish_csv 或核验 → 再读文件 → 发布判断
# 例子与预期　在 2 行样例中删掉最后一行，count=2 时拒绝。
def validate_rows(path, expected, count, mode):  # 把文件与第二遍对象逐行比对。
    """Reparse all rows, checking both canonical spelling and decoded binary64 values."""  # 同时检查字符形式和双精度数值。
    with path.open("rb") as raw:  # 先看未解码字节。
        require(raw.read(3) == b"\xef\xbb\xbf", "BOM missing")  # 检查表格软件识别编码所需的文件头。
    with path.open(encoding="utf-8-sig", newline="") as fh:  # 交给 CSV 解析器处理字段内换行。
        reader = csv.reader(fh, strict=True)  # 严格解析引号配对。
        require(next(reader, None) == HEADER and len(HEADER) == 38, "CSV header")  # 列名、顺序、宽度必须全部匹配。
        i = 0  # 新读出的首条对应原序零。
        for obj in expected:  # 按可信流驱动，防止漏尾。
            validate_record(obj, i, mode)  # 检查参考记录本身也合规。
            cells = next(reader, None)  # 提前耗尽时得到空值。
            require(cells == format_row(obj), f"CSV round trip row {i}")  # 即使数值接近，非规范文本也会被发现。
            nums = [obj["scored_length_ratio"], obj["stage1_weighted"]] + (  # 取两个汇总数再接 21 个分数。
                obj["weighted_scores"] or [None] * 21  # 未产生分数时补未知占位。
            )  # 共 23 个需要对照的数值位置。
            for token, value in zip(cells[7:9] + cells[12:33], nums, strict=True):  # 按两段真实列位置严格配对。
                require(  # 独立检查还原后的值。
                    token == NA if value is None else float(token) == value,  # 缺失只能拼作 NA，其余精确相等。
                    "Numeric precision loss",  # 示例 0.30000000000000004 不可缩为 0.3。
                )  # 继续下一个数值位置。
            i += 1  # 成功比较后才推进行号。
        require(i == count and next(reader, None) is None, "Row count")  # 既不能少预期行，也不能多文件尾行。


# 用途　写入临时主表，再从独立流复核
# 参数　out 为暂存目录，records 为记录流，replay 为独立回读函数，count 为应写的记录数，mode 为运行模式，monitor 为进度对象
# 返回与影响　无返回值，产生一张已回读的 CSV
# 上下游　advance → 临时目录 → commit
# 例子与预期　Z 有两条原记录，即使没有单位，也要写一行列名和两行数据。
def publish_csv(out, records, replay, count, mode, monitor):  # 写入临时主表，再从独立流复核。
    monitor.begin("write", count)  # 分母是输入记录总数。
    written = 0  # 计数不含列名。
    with (out / CSV).open("x", encoding="utf-8-sig", newline="") as dst:  # 独占创建，不覆盖用户已有文件。
        writer = csv.writer(dst, lineterminator="\n")  # 固定行尾，消除平台差异。
        writer.writerow(HEADER)  # 列名只写一次。
        for obj in records:  # 每次只消费一条汇总对象。
            validate_record(obj, written, mode)  # 写入前防止错位。
            writer.writerow(format_row(obj))  # 文本包含逗号时由库加引号。
            written += 1  # 记录成功写完的行数。
            monitor.tick(written)  # 按记录推送进度。
    require(written == count, "Incomplete record stream")  # 流过早结束时不发布主表。
    validate_rows(out / CSV, replay(), count, mode)  # 关闭文件后由新流复查全部单元格。
    monitor.emit()  # 记录这一阶段最终进度。
