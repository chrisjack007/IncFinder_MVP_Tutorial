"""Streaming record planning and aggregation, transactional runs and read-only checks."""  # 唯一调度层掌握身份、阶段边界和交付顺序。

import csv  # 写入 13 列计划。
import os  # 连目录中的失效链接也视为已占用的名字。
import shlex  # 给恢复路径加上可供 Bash 安全复制的引号。
import hashlib  # 累加记录流身份。
import shutil  # 复制上游到独立目录。
import sys  # 向标准错误报告诊断。
import uuid  # 并行任务各自取完整随机编号。
from collections import Counter  # 在一遍流中统计五种记录状态。
from contextlib import ExitStack, nullcontext  # 跨多个分支持锁，未导出时不建文件。
from functools import partial  # 把固定参数绑定成可重复读取的回调。
from itertools import groupby, zip_longest  # 按原序分组并发现两条流长度不一。
from pathlib import Path  # 明确真实目录与相对交付名。
from tempfile import TemporaryDirectory  # 隔离即将替换的阶段结果。

import encode_ntv3  # 只向编码器交付可算单位。
import numpy as np  # 按行和列执行数值汇总。
import predict_rf  # 调用预测和独立判定核验。
import read_sequences as reader  # 两遍共用同一解析逻辑。
import write_csv as writer  # 将规范对象交由写表层检查。
from common import (  # 共用一份文件契约。
    CSV,  # 最终用户主表。
    F_META,  # 上游特征凭证。
    FILES,  # 按阶段管理的文件组。
    FRAG,  # 可选片段检查文件。
    INDEX,  # 按特征行号定位。
    INDEX_FIELDS,  # 固定四列用于连接。
    JSONL,  # 逐条明细的相对路径。
    MANAGED,  # 只允许处置登记文件。
    MAP,  # 原始记录到单位的关系。
    MAP_FIELDS,  # 固定映射顺序。
    P_META,  # 预测阶段凭证。
    STAGES,  # 五个有提交点的阶段。
    Error,  # 保留退出状态。
    asset_rows,  # 选择正式资产定义。
    compact,  # 统一逐行摘要的文本。
    contract,  # 读取冻结的计算约定。
    digest,  # 计算单位字节身份。
    error_code,  # 分清局部和进程异常。
    lock,  # 限制并发访问。
    path_for,  # 按工程根解析配置路径。
    read_json,  # 严格读取历史依据。
    require,  # 前提不满足立即停止。
    rules,  # 每个阶段单独识别变化。
    sha,  # 对磁盘实物求摘要。
    signature,  # 比较结构化对象。
    space,  # 预估新结果需要的空间。
    table,  # 逐行消费制表文件。
    thresholds,  # 取列对应的判定下限。
    utc,  # 给任务增加时间信息。
    versions,  # 记录本次包环境。
    write_json,  # 独占创建回执文件。
)  # 控制层无需重写这些工具。

DONE = ("completed", "reused")  # 自己计算与核准复用都可作为上游。
RECEIPT = "run.json"  # 准备信息嵌在这份统一回执内。
RESOURCE_KEYS = ("device", "batch_size", "max_batch_bases", "threads", "rf_block")  # 记录实际生效的计算资源。
OUTCOMES = ("predicted", "skipped", "unscoreable", "incomplete", "failed")  # 统计单位是原始记录，区别于阶段状态。


# 用途　算出一条记录的闭区间
# 参数　length 为碱基长度
# 返回与影响　逐个产生整数起止坐标
# 上下游　plan_rows → 依序切片
# 例子与预期　segments(10001) 给出 (1,5000)、(5001,10001)，短尾得以重新分配。
def segments(length):  # 算出一条记录的闭区间。
    """One-based closed intervals. Rebalance the last full window before a short tail."""  # 坐标从 1 起，两端都算在内。
    start = 1  # 第一段从首位开始。
    while length - start + 1 > 10000:  # 剩余可装入一段时不再切。
        width = 5000 if length - start + 1 < 10200 else 10000  # 直接切会留下不足 200 的尾段时先取 5000。
        yield start, start + width - 1  # 闭区间末位须减一。
        start += width  # 下一段首位紧接上一段末位。
    yield start, length  # 余下部分只发一次。


# 用途　为每条原始记录规划零到多个可算单位
# 参数　rec 为原始记录，mode 为运行模式
# 返回与影响　逐个给出 位置映射的 13 列（含身份、区间、权重、状态）和可选片段文本
# 上下游　prepare 和 iter_units → 映射行或二次核对
# 例子与预期　行号 0 的 10001 bp 合规记录在 direct 下跳过，weighted 下有两个单位。
def plan_rows(rec, mode):  # 为每条原始记录规划零到多个可算单位。
    seq = rec.sequence  # 取规范化后的文本。
    if seq is None:  # 有记录边界但长度无法确认。
        yield (  # 仍要给这行留下映射。
            [rec.row_index, rec.record_id, rec.header, "", rec.sha256]  # 保留原文和摘要，长度不冒充零。
            + [""] * 6  # 没有可用单位，留六个空位置。
            + ["skipped", "invalid_character"],  # 明确局部跳过原因。
            None,  # 不传递序列正文。
        )  # 发出占位计划行。
        return  # 避免继续取未知长度。
    size = len(seq)  # 已知空序列长度确为零。
    base = [rec.row_index, rec.record_id, rec.header, size, rec.sha256]  # 同条记录各片段共享前五项。
    status = "skipped"  # 默认无资格，按优先级覆盖。
    if not size:  # 空值优先于字符检查。
        reason = "empty_sequence"  # 空记录仍保留原始位置。
    elif set(seq) - set("ACGTN"):  # 允许大小写统一后的五种字符。
        reason = "invalid_character"  # 结构可读时只跳过当前记录。
    elif not seq.strip("N"):  # 去掉首尾 N 后仍为空表示全 N。
        status, reason = "unscoreable", "all_n_sequence"  # 即使也过短，主因仍为全 N。
    elif size < 200:  # 两个模式共享长度下限。
        reason = "below_minimum_length"  # 不够最短输入的记录不送模型。
    elif mode == "direct" and size > 10000:  # 只有整条模式有这个上限。
        reason = "above_maximum_length"  # 不自动切换运行模式。
    else:  # 处理当前模式接受的记录。
        for k, (a, b) in enumerate(segments(size), 1):  # 片段序号从 1 起，整条也有第一段。
            unit = f"R{rec.row_index:06d}_S{k:03d}"  # 用位置建唯一身份，重复标题不会合并。
            part = seq[a - 1 : b]  # 左端减一，右端恰好是切片开界。
            weight = repr(len(part) / size) if mode == "weighted" else ""  # 全长作分母，整条模式不填权重。
            status, reason = ("ready", "" if rec.record_id else "missing_header")  # 无标题也能计算，保留提示。
            if not part.strip("N"):  # 全长并非全 N 时局部仍可能全 N。
                status, reason = "unscoreable", "all_n_fragment"  # 保留坐标并记录不能评分的原因。
            yield base + [unit, k, a, b, weight, digest(part.encode()), status, reason], part  # 产出映射值及本次内存文本。
        return  # 避免再产生额外占位行。
    yield base + [""] * 6 + [status, reason], None  # 整条未规划时仍让 CSV 能回填。


# 用途　完整预检并登记 R、M、N
# 参数　path 指向可读的原始 FASTA 或 FASTQ 文件，可用 gzip 压缩。全量预检写入 out 暂存目录的映射。run 是待填充的运行回执，monitor 接收准备进度。
# 返回与影响　就地更新 run，另存映射和可选片段
# 上下游　advance → iter_records 与 plan_rows → 暂存映射
# 例子与预期　direct 的 T6 得到 6、6、3，默认不存片段。
def prepare(path, out, run, monitor):  # 完整预检并登记 R、M、N。
    monitor.begin("prepare", reader.source_info(path)["size"])  # 初检按原始文件字节推进。
    facts = {}  # 让解析器耗尽后回填文件事实。
    count = units = 0  # 映射行数 M 与计算行数 N 分开。
    (out / MAP).parent.mkdir(parents=True, exist_ok=True)  # 映射放在提交前的暂存层。
    export = "fragments" in run["exports"]  # 只有明确选择才保存片段。
    with (  # 用同一生命周期关闭两份输出。
        (out / MAP).open("x", encoding="utf8", newline="") as dst,  # 独占创建原始映射。
        (out / FRAG).open("x", encoding="utf8") if export else nullcontext() as fasta,  # 无需片段时切换到空上下文。
    ):  # 关闭后才能对完整映射求摘要。
        rows = csv.writer(dst, delimiter="\t", lineterminator="\n")  # 固定制表分隔和换行。
        rows.writerow(MAP_FIELDS)  # 表头不计入 M。
        for rec in reader.iter_records(path, facts, monitor):  # 按原始顺序扫描全文件。
            for row, seq in plan_rows(rec, run["length_mode"]):  # 当前记录可能产生多个片段。
                rows.writerow(row)  # 只写元数据，不重复保存整个原文件。
                count += 1  # 每个映射位置都计入 M。
                units += int(row[-2] == "ready")  # 只有 ready 才增加 N。
                if fasta and seq is not None:  # 跳过未规划的占位行。
                    fasta.write(f">{row[5]}\n{seq}\n")  # 片段用唯一单位名作标题。
            monitor.detail = f"records={rec.row_index + 1} map_rows={count}"  # 日志同时给出记录数和映射数。
    if run.get("input_sha256"):  # 复算或重新准备时已有原始身份。
        require(run["input_sha256"] == facts["sha256"], "Input bytes changed")  # 已有身份不可由新文件悄悄覆盖。
    info = dict(  # 构造独立可验的准备段。
        schema_version="1",  # 标明这七个键的结构版本。
        run_id=run["run_id"],  # 区分本次准备所属任务。
        length_mode=run["length_mode"],  # 模式决定如何解释坐标。
        input_path=str(path),  # 保留首次定位依据。
        input_sha256=facts["sha256"],  # 原始字节决定输入身份。
        map_sha256=sha(out / MAP),  # 将准备段绑定到完整映射。
        prepare_rules_sha256=rules()["prepare"],  # 解析和切分规则也参与准备身份。
    )  # 此对象嵌入统一的运行回执。
    run.update(  # 补齐此次预检产生的运行事实。
        prepare=info,  # 保存七项准备信息。
        prepare_sha256=signature(info),  # 独立校验该段避免受进度变化影响。
        input_info=facts,  # 保留读完后的大小与记录数。
        input_sha256=facts["sha256"],  # 顶层快速比对原输入。
        record_count=facts["records"],  # R 决定主表数据行数。
        map_count=count,  # M 可因切段超过 R。
        unit_count=units,  # N 决定模型矩阵高度。
        actual_path=str(path),  # 记录本次真实读取路径。
        second_pass=None,  # 尚未完成编码重读。
    )  # 更新内存后仍需事务提交。
    monitor.emit()  # 发布准备阶段末次进度。


# 用途　找到与原输入同一身份的文件
# 参数　folder 为运行目录，run 为运行回执，override 为显式改址，force 为强制校验
# 返回与影响　已解析的文件路径
# 上下游　恢复、编码或复查 → 二次读取
# 例子与预期　同字节文件用 override 改址可通过，异内容不回退。
def locate(folder, run, override=None, force=False):  # 找到与原输入同一身份的文件。
    path = Path(override or run.get("actual_path") or run["prepare"]["input_path"])  # 显式位置优先，其次最近位置和准备时位置。
    if not override and not path.is_absolute():  # 历史相对路径由回执所在目录解释。
        path = folder / path  # 避免迁移后依赖启动目录。
    path = path.resolve()  # 得到本次绝对位置。
    info = reader.source_info(path)  # 显式错址直接由读取层报告。
    before = run.get("input_info")  # 取上次完成预检的元数据。
    if before:  # 已有文件事实才可比较。
        require(before["size"] == info["size"], "Input size changed")  # 先以便宜的尺寸判断变化。
        if override or force or before["mtime_ns"] != info["mtime_ns"]:  # 移址、强制核验或时间变化时核全文件。
            require(sha(path) == run["input_sha256"], "Input SHA-256 mismatch")  # 即使同名也不接受字节身份不同。
    return path  # 正常编码第二遍还会随读取核摘要。


# 用途　重读时逐一比对计划和真实序列
# 参数　path 指向已完成预检并核对定位的原始 FASTA 或 FASTQ 文件，可用 gzip 压缩。第二遍仍须读到 EOF。folder 是含已登记映射的目录，run 提供原件摘要、模式和预期行数。
# 返回与影响　只为 ready 单位依次产生 (feature_index, unit_id, 序列, 单位摘要)。完全耗尽后才把第二遍核验信息写入 run。
# 上下游　编码调用 → plan_rows → 批次组织
# 例子与预期　T6 direct 读取原始位置 0–5，送出 row_index 0、4、5 的单位，对应 feature_index 0、1、2。中间的 A second、C short 为 skipped，D unknown 为 unscoreable。末条 F one 为 ready。即使其他输入的尾部没有可计算单位，也要读到 EOF 核验。
def iter_units(path, folder, run):  # 重读时逐一比对计划和真实序列。
    """The generator must reach EOF, including every skipped row, before committing."""  # 迭代到文件末尾才算第二遍完成。
    expected = table(folder / MAP, MAP_FIELDS)  # 逐行打开已登记映射。
    facts = {}  # 接收本遍独立文件证据。
    count = 0  # 按实际送入编码的数量编号。
    for rec in reader.iter_records(path, facts):  # 再次扫描原文件，省去片段文件依赖。
        for planned, seq in plan_rows(rec, run["length_mode"]):  # 复用相同判断，不凭上次标题查找。
            row = next(expected, None)  # 每次精确消耗一行准备依据。
            require(  # 核对所有字段而非只核 ID。
                row and list(row.values()) == list(map(str, planned)),  # 把计划转成文件中的字符串再逐列比。
                f"Record or unit changed: row {rec.row_index}",  # 指出最先失配的原始位置。
            )  # 跳过行也不能省略核对。
            if row["plan_status"] == "ready":  # 只为可编码行分配位置。
                yield count, row["unit_id"], seq, row["unit_sha256"]  # count 是紧凑的全局 feature_index。用 unit_id 回查映射中的 row_index。
                count += 1  # 紧凑矩阵中无占位空洞。
    require(  # 流结束后再核全局不变量。
        next(expected, None) is None  # 映射尾部不许多余。
        and count == run["unit_count"]  # 实际输出应为 N。
        and facts["records"] == run["record_count"]  # 记录数也必须是 R。
        and facts["sha256"] == run["input_sha256"],  # 连文件尾部变化都要识别。
        "Second pass differs",  # 禁止把半途产生的矩阵当完整结果。
    )  # 全部一致才登记重读完成。
    run.update(actual_path=str(path), second_pass=facts)  # 保存本次真实位置和二次核验事实。


# 用途　按原始行号把映射与索引连接
# 参数　folder 为运行目录，run 为运行回执，indexed 为是否连接索引
# 返回与影响　逐组给出整条映射及有效行位置
# 上下游　核验、汇总或可信明细读取 → 按组消费
# 例子与预期　W0 有 4 组对应 5 行映射，最后应只消耗 4 条索引。
def groups(folder, run, indexed):  # 按原始行号把映射与索引连接。
    """Check the ordered join without loading either TSV in full."""  # 利用顺序连接避免对两张长表全量建字典。
    index = iter(table(folder / INDEX, INDEX_FIELDS)) if indexed else None  # 零单位或准备复查时不打开索引。
    records = units = total = 0  # 三个计数对应 R、N、M。
    mapping = table(folder / MAP, MAP_FIELDS)  # 先按契约验映射列。
    for key, group in groupby(mapping, lambda r: r["row_index"]):  # 同一原始位置的映射行必须相邻。
        rows = list(group)  # 只保留当前原始记录的所有片段。
        first = rows[0]  # 首行代表整组记录身份。
        require(key == str(records) and len(first["sequence_sha256"]) == 64, "Record identity")  # 验证原序完整且序列摘要有固定宽度。
        length = int(first["length_bp"]) if first["length_bp"] else None  # 空白长度还原为未知。
        positions = []  # 准备收集有效矩阵位置。
        last = 0  # 首段前的末端为零。
        for k, row in enumerate(rows, 1):  # 同一记录内从片段 1 重新编号。
            total += 1  # 累计映射行数。
            status = row["plan_status"]  # 取计划状态而非预测结果。
            require(  # 同组每行保留相同记录身份。
                status in ("skipped", "unscoreable", "ready")  # 无重复状态，重复序列独立处理。
                and all(row[f] == first[f] for f in MAP_FIELDS[:5]),  # 对照前五列避免拼入别的记录。
                "Mixed record",  # 定位混合身份的分组。
            )  # 下一步区分占位与实际单位。
            if not row["unit_id"]:  # 没有规划单位的记录。
                require(  # 检查空单位的适用条件。
                    len(rows) == 1  # 只能占一行。
                    and status != "ready"  # 可算行不许没有单位。
                    and (length is not None or status == "skipped"),  # 未知长度只能属于跳过记录。
                    "Missing unit",  # 防止缺数据误判为零单位。
                )  # 合规占位无需检验坐标。
                continue  # 不推进特征行计数。
            a, b = int(row["start_bp"]), int(row["stop_bp"])  # 坐标转整数以便检查连续性。
            require(  # 核对从原始行到片段的映射。
                row["unit_id"] == f"R{records:06d}_S{k:03d}"  # 同名输入也有不同位置编号。
                and row["segment_index"] == str(k)  # 单位次序必须与文件一致。
                and a == last + 1  # 相邻片段无空洞也不重叠。
                and a <= b <= length  # 排除反向区间或越过全长。
                and len(row["unit_sha256"]) == 64  # 要求保留单位摘要。
                and status != "skipped",  # 跳过记录没有正式片段。
                "Unit coordinates",  # 标识或坐标错误均不可继续。
            )  # 当前段已经确定。
            last = b  # 记住末位，供下一段比较。
            if run["length_mode"] == "direct":  # 整条模式只能有一个单位。
                require(  # 用身份与空权重共同验证。
                    not row["weight"]  # 不能混入片段系数。
                    and row["sequence_sha256"] == row["unit_sha256"]  # 整条输入与唯一单位同字节。
                    and len(rows) == 1,  # 禁止偷偷拆分整条。
                    "Direct record",  # 错误指向整条模式的约束。
                )  # 整条不再验权重。
            else:  # 加权模式需要按全长复核。
                require(float(row["weight"]) == (b - a + 1) / length, "Weight")  # 闭区间长度等于末减首加一。
            if status == "ready":  # 有效单位才消耗特征行。
                if index is not None:  # 准备阶段可不带特征。
                    idx = next(index, None)  # 索引短于计划时得到空值。
                    require(  # 四项必须同时相符。
                        idx  # 确认有可消费的索引行。
                        and list(idx.values())  # 取索引列的约定顺序。
                        == [str(units), row["unit_id"], str(b - a + 1), row["unit_sha256"]],  # 比对行号、名称、长度及单位摘要。
                        "Feature join",  # 防止拿另一任务矩阵套用。
                    )  # 位置可安全关联到该片段。
                positions.append((units, row))  # 保留原矩阵位置和对应映射行。
                units += 1  # 全文件连续递增，不随记录重置。
        require(not last or last == length, "Incomplete coverage")  # 有片段时终点必须覆盖完整原序列。
        records += 1  # 推进下一个原始行号。
        yield rows, positions  # 把本条记录和计算位置交给汇总层。
    require(  # 耗尽后检测全局一致性。
        (records, total, units) == (run["record_count"], run["map_count"], run["unit_count"])  # 三个总数必须同时正确。
        and (index is None or next(index, None) is None),  # 应恰好消费完所有索引。
        "Record/map/feature counts",  # 多余或缺少行都拒绝。
    )  # 完成全文件连接验证。


# 用途　按固定次序还原命中名称
# 参数　mask 为标签掩码
# 返回与影响　标签名列表
# 上下游　summarize → 两列辅助证据和正式判断
# 例子与预期　21 个假值得到 []，两个真值按表头原序返回。
def label_names(mask):  # 按固定次序还原命中名称。
    return [name for name, yes in zip(writer.LABELS, mask, strict=True) if yes]  # 按词表而非概率大小排序，列数不符会报错。


# 用途　把同一条原始记录的证据合并
# 参数　rows 为当前组映射，positions 为有效行位置，arrays 为数组组，mode 为运行模式，cuts 为阈值向量
# 返回与影响　含 18 个键的字典
# 上下游　aggregate → 单记录判定 → 写出
# 例子与预期　两片只有一片成功时返回 incomplete，不对剩余片段重新归一化。
def summarize(rows, positions, arrays, mode, cuts):  # 把同一条原始记录的证据合并。
    row = rows[0]  # 相同原始位置只生成一个结果对象。
    weighted = mode == "weighted"  # 选择整条或全长加权分支。
    result = dict.fromkeys(writer.FIELDS)  # 先把 18 项设为未知。
    result.update(  # 将原始身份及准备状态填入记录。
        row_index=int(row["row_index"]),  # 还原零基整数原序。
        record_id=row["record_id"],  # 同名文本不合并。
        header=row["header"],  # 保留描述文字。
        length_mode=mode,  # 标明分数解释方式。
        length_bp=int(row["length_bp"]) if row["length_bp"] else None,  # 已知空为零，未知保留空值。
        status=row["plan_status"],  # 未进入模型时沿用计划状态。
        reason=row["reason"],  # 缺标题提示也可能保留。
        failed_unit_ids=[],  # 失败单位按实际位置添加。
    )  # 此时没有任何正式判断。
    if weighted:  # 片段字段仅在加权模式有定义。
        result.update(  # 记录有单位名的位置数。
            fragment_count=sum(bool(r["unit_id"]) for r in rows), fragment_support_reason=""  # 占位行不计入片段，暂无支持说明。
        )  # 至此已填好非评分字段。
    if not positions:  # 不存在可计算位置。
        return result  # 让跳过和不可评分的记录保留原位。
    valid = []  # 仅收集有有效判断的全局下标。
    for idx, part in positions:  # 按原记录包含的计算位置检查。
        if arrays["internal_status"][idx] == "failed":  # 用单位终态识别有证据的失败。
            result["failed_unit_ids"].append(part["unit_id"])  # 给用户可查的稳定编号。
        else:  # 正常未过门仍是有效判断。
            valid.append(idx)  # 保留其真实矩阵行。
    if len(valid) < len(rows):  # 准备不可评和计算失败都可能造成缺口。
        result.update(  # 有缺口时不重标权重。
            status="incomplete" if valid else "failed",  # 有局部结果为不完整，否则为失败。
            reason="calculation_failed" if result["failed_unit_ids"] else "all_n_fragment",  # 计算失败优先于全 N 片段提示。
        )  # 正式门控与标签仍未知。
        if valid:  # 保留还能核验的局部支持。
            result.update(  # 仅写辅助证据。
                incomplete_fragment_labels=label_names(arrays["labels"][valid].any(axis=0)),  # 按类取并集，不计为正式命中。
                fragment_support_reason="full_length_incomplete",  # 说明为何没有全长判断。
            )  # 局部无命中是已知空列表。
        return result  # 不允许带缺口的数据进入全长计算。
    if weighted:  # 以下只处理所有单位都完整的情况。
        weights = np.array([float(r["weight"]) for r in rows], dtype=np.float64)  # 按映射读入双精度权重。
        first = float(np.dot(weights, arrays["stage1"][valid]))  # 点积得到全长第一阶段分数。
        passed = arrays["gate"][valid] == 1  # 各片段独立门控，后面只取通过者的证据。
        gate = int(first >= 0.5)  # 判定全长门控时用未舍入值。
        result.update(stage1_weighted=first, scored_length_ratio=float(weights[passed].sum()))  # 分别保留全长分数和过门部分所占比例。
        hits = []  # 尚无正式标签。
        if gate:  # 通过全长门控才计算正式 21 列。
            local = np.where(passed[:, None], arrays["stage2"][valid], 0.0)  # 仅对正常未过门片段按零贡献处理。
            scores = (local * weights[:, None]).sum(axis=0)  # 片段沿行加权求和，不对过门部分重新归一化。
            hits = label_names(scores >= cuts)  # 逐列对照冻结阈值。
            result["weighted_scores"] = scores.tolist()  # 转成可写 JSON 的普通列表。
        candidates = [  # 提取局部存在而正式结果没有的标签。
            name for name in label_names(arrays["labels"][valid].any(axis=0)) if name not in hits  # 按固定次序从局部并集中扣除正式命中。
        ]  # 候选不会增加正式计数。
        result.update(candidate_labels=candidates, incomplete_fragment_labels=[])  # 完整记录的不完整证据明确为空。
        if candidates:  # 有候选才需要解释。
            result["fragment_support_reason"] = (  # 区分总门控和标签阈值。
                "below_full_length_label_threshold" if gate else "full_length_gate_rejected"  # 两种原因按全长门控选择。
            )  # 该原因仅针对辅助证据。
    else:  # 整条模式可直接沿用单位判断。
        gate = int(arrays["gate"][valid[0]])  # 只有唯一的有效位置。
        hits = label_names(arrays["labels"][valid[0]])  # 取其已判定的 21 项命中。
    result.update(  # 完整结果统一成同一结构。
        status="predicted",  # 即使无命中也是一次有效预测。
        gate_pass=gate,  # 保留未过门与过门无命中的区别。
        predicted_label_count=len(hits),  # 只统计正式标签。
        result=";".join(hits) if hits else "Inc Unclassified",  # 两种有效无命中都显示同一正式文本。
    )  # 未产生的辅助字段仍保留未知。
    return result  # 返回给流式输出。


# 用途　组织单位到原记录的归并
# 参数　folder 为运行目录，run 为运行回执
# 返回与影响　按原序产生记录对象
# 上下游　record_stream → groups 和 summarize → 上层消费
# 例子与预期　Z 输入 N=0 仍产生两个记录对象，不读概率包。
def aggregate(folder, run):  # 组织单位到原记录的归并。
    n = run["unit_count"]  # 读取实际矩阵行数。
    arrays = predict_rf.check_prediction(folder, n) if n else {}  # 零单位无需打开预测文件。
    cuts = np.array(thresholds())  # 以固定列序构造比较向量。
    for rows, positions in groups(folder, run, bool(n)):  # 将映射按原记录归组后再关联特征。
        yield summarize(rows, positions, arrays, run["length_mode"], cuts)  # 每组只返回一条结果。


# 用途　在顺序消费过程中统计与封存摘要
# 参数　folder 为运行目录，run 为运行回执，monitor 为进度对象，export 为可选明细流
# 返回与影响　惰性记录流，耗尽后更新或比对 summary
# 上下游　advance 或常规核验 → aggregate → 明细或写表
# 例子与预期　同一份 T6 二次消费，五种状态数与明细摘要相同。
def record_stream(folder, run, monitor=None, export=None):  # 在顺序消费过程中统计与封存摘要。
    hasher = hashlib.sha256()  # 同时为明细及未导出时的核验建立摘要。
    stats = Counter(dict.fromkeys(OUTCOMES, 0))  # 零次出现的状态也显式保留。
    failures = 0  # 单位失败数与失败记录数不同。
    for i, obj in enumerate(aggregate(folder, run)):  # 按原始顺序消费一次汇总。
        writer.validate_record(obj, i, run["length_mode"])  # 导出前核对象结构与原始位置。
        line = (compact(obj) + "\n").encode()  # 确定逐行紧凑表示及换行字节。
        hasher.update(line)  # 增量计算，无需把所有结果放入内存。
        stats[obj["status"]] += 1  # 每个对象只累计一种终态。
        failures += len(obj["failed_unit_ids"])  # 同条记录可能有多个失败位置。
        if export:  # 只在需要明细时保留文件。
            export.write(line)  # 写入参与摘要计算的同一批字节。
        if monitor:  # 独立复核可不显示业务进度。
            monitor.tick(i + 1)  # 零基序号加一才是完成数。
        yield obj  # 给写表层的是原对象。
    result = dict(  # 完整耗尽才有可信全局统计。
        records=dict(stats),  # 序列级计数。
        failed_units=failures,  # 单位级失败数。
        successful_units=run["unit_count"] - failures,  # 正常门控拒绝也算成功。
        records_sha256=hasher.hexdigest(),  # 绑定全部记录及其顺序。
    )  # 下次只写表时据此核验。
    if run.get("summary") is not None:  # 已有依据的读取不可改写原结论。
        require(result == run["summary"], "Aggregate evidence mismatch")  # 摘要及统计都要相等。
    else:  # 只有首次汇总创建新依据。
        run["summary"] = result  # 由控制层负责后续落盘。


# 用途　只读回放经过封存的记录
# 参数　folder 为运行目录，run 为运行回执，detail 为核准的明细文件
# 返回与影响　逐条给出已核对对象，末尾检查全流
# 上下游　只写表、恢复或核验 → 归属核对 → 写表
# 例子与预期　用已完成练习的明细写表，调换两行会被拒绝，业务汇总调用应为零。
def trusted_records(folder, run, detail):  # 只读回放经过封存的记录。
    """Replay the sealed summary. Validate attribution without running aggregation."""  # 验证已有明细，不再调业务汇总。
    summary = run.get("summary") or {}  # 取得当时封存的统计。
    digest_value = summary.get("records_sha256")  # 定位明细流的字节身份。
    require(digest_value and "records" in summary, "Missing summary evidence", 21)  # 无证据不得从头推算补齐。
    regular(detail)  # 排除目录或链接替换。
    require(sha(detail) == digest_value, "JSONL digest")  # 先验完整内容再按行读。
    failures = set()  # 准备重建失败归属。
    if run["unit_count"]:  # 零单位不需要预测回执。
        meta = read_json(folder / P_META)  # 只读已登记的失败位置。
        failures = {f["feature_index"] for f in meta["failures"]}  # 用全局行号和索引相接。
    counts = Counter(dict.fromkeys(OUTCOMES, 0))  # 保留零计数项便于逐项比较。
    hasher = hashlib.sha256()  # 重建标准格式的摘要。
    rows = groups(folder, run, bool(run["unit_count"]))  # 按原序取组，避免按名称错误配对。
    records = writer.records_from_json(detail)  # 明细每行一个原始记录。
    for index, (record, group) in enumerate(zip_longest(records, rows)):  # 较短一方填空，暴露多行或少行。
        require(isinstance(record, dict) and group is not None, "JSONL row count")  # 缺映射或缺记录均拒绝。
        writer.validate_record(record, index, run["length_mode"])  # 验证 18 键、顺序与模式。
        parts, positions = group  # 分开全部片段和实际计算行。
        first = parts[0]  # 取原始身份锚点。
        length = int(first["length_bp"]) if first["length_bp"] else None  # 映射空长度不能读成零。
        require(  # 对比原文和记录长度。
            record["length_bp"] == length  # 长度必须一致，包括未知。
            and record["record_id"] == first["record_id"]  # 用户 ID 原样对应。
            and record["header"] == first["header"],  # 完整标题也不可丢失。
            "JSONL record identity",  # 身份不符不能交付。
        )  # 继续检查片段级证据。
        if run["length_mode"] == "weighted":  # 加权模式单独核对单位数。
            require(  # 排除空占位对计数的影响。
                record["fragment_count"] == sum(bool(row["unit_id"]) for row in parts),  # 只统计有单位标识的行。
                "JSONL fragment count",  # 防止明细少记片段。
            )  # 片段数独立于计算成败。
        failed = [row["unit_id"] for i, row in positions if i in failures]  # 把失败特征位置还原成单位名列表。
        require(record["failed_unit_ids"] == failed, "JSONL failure attribution")  # 确认错误落在正确记录。
        valid = len(positions) - len(failed)  # 扣除真正失败的位置。
        status, reason = first["plan_status"], first["reason"]  # 未进入模型的记录沿用准备原因。
        if positions:  # 有计算计划时重查结果状态。
            if valid == len(parts):  # 所有实际片段都给出有效结论。
                status = "predicted"  # 门控未过也允许是预测成功。
            else:  # 部分或全部计算不完整。
                status = "incomplete" if valid else "failed"  # 按有效数量区分两种终态。
                reason = "calculation_failed" if failed else "all_n_fragment"  # 单一主因遵循同一优先序。
        require(record["status"] == status and record["reason"] == reason, "JSONL state")  # 只核验归属，不从概率重新汇总。
        counts[status] += 1  # 按已核状态重新统计。
        hasher.update((compact(record) + "\n").encode())  # 使用与首次写出一致的序列化。
        yield record  # 逐条交给写入或回读。
    require(  # 还要等流结束后核全局依据。
        summary  # 取原始记录统计。
        == dict(  # 与本次读出的结果逐键对照。
            records=dict(counts),  # 五类终态合计应为 R。
            failed_units=len(failures),  # 失败集合按单位计。
            successful_units=run["unit_count"] - len(failures),  # 总数由已核映射决定。
            records_sha256=hasher.hexdigest(),  # 规范化重编码应得到原始摘要。
        ),  # 任何一项差异都会拒绝。
        "JSONL summary mismatch",  # 说明明细与封存证据不符。
    )  # 通过后方可提交。


# 用途　列出当前阶段必须保持一致的上游
# 参数　run 为运行回执，stage 为当前阶段
# 返回与影响　数据依据到摘要的字典
# 上下游　提交和核验 → 阶段回执
# 例子与预期　N=0 的 aggregate 不依赖不存在的索引和预测回执。
def dependencies(run, stage):  # 列出当前阶段必须保持一致的上游。
    n = run.get("unit_count")  # 计算单位为零时依赖不同。
    names = {  # 每个阶段仅列直接使用的文件。
        "prepare": [],  # 准备的依据是原文件。
        "encode": [MAP],  # 编码按准备映射重读。
        "predict": [F_META],  # 预测通过特征回执绑定矩阵与索引。
        "aggregate": [MAP] + ([INDEX, P_META] if n else []),  # 汇总总要映射，有计算才需索引和预测回执。
        "write": [],  # 写表另用记录流摘要。
    }[stage]  # 只选本次需要的集合。
    deps = {name: run["files"][name]["sha256"] for name in names}  # 保存文件的实际内容身份。
    if stage == "write":  # 写表必须验证汇总对象。
        deps["records"] = run["summary"]["records_sha256"]  # 即使未导出也要保留逻辑摘要。
    if stage != "prepare":  # 后继阶段都需要同一准备段。
        deps["prepare"] = run["prepare_sha256"]  # 防止复用旧切分规则的产物。
    deps["input"] = run["input_sha256"]  # 共同绑定原始字节。
    return deps  # 交给提交或后续核验。


# 用途　把已经生成的文件登记成可核对对象
# 参数　path 指向已生成且可读的单个产物文件。读取实际字节数并计算 SHA-256，用于清单登记。已存在的空文件可登记为 0 字节。
# 返回与影响　含状态、字节数与摘要的字典
# 上下游　提交和复算 → 文件清单
# 例子与预期　对空文件登记大小为 0，与未生成区分。
def descriptor(path):  # 把已经生成的文件登记成可核对对象。
    return dict(status="present", size=path.stat().st_size, sha256=sha(path))  # 用类型状态、大小和完整文件摘要验明实物。


class RunState(dict):  # 在字典之外保留读取时的回执身份。
    """Bind a working copy to the receipt read under the directory lock."""  # 用于在提交前检测持锁期间发生的外部修改。

    receipt = None  # 新任务尚无旧回执可核。


# 用途　限定要读取或替换的对象
# 参数　path 为已有文件
# 返回与影响　通过后无返回值
# 上下游　registered 或明细回放 → 路径实物
# 例子与预期　把主表名换成目录，即使名字正确也会拒绝。
def regular(path):  # 限定要读取或替换的对象。
    require(  # 拒绝绕到预期目录以外的对象。
        not path.is_symlink()  # 末级文件本身不得是符号链接。
        and not any(p.is_symlink() for p in path.parents)  # 同时逐级检查上层路径。
        and path.resolve() == path,  # 解析真路径后位置仍须相同。
        f"Unsafe path: {path.name}",  # 报告不可信目标。
    )  # 路径通过再检查文件类型。
    require(path.is_file() and path.lstat().st_nlink == 1, f"Expected a private file: {path.name}")  # 拒绝目录、缺件或多硬链接。


# 用途　核实已登记的单件实物
# 参数　folder 为运行目录，name 为名称，info 为登记信息
# 返回与影响　无返回值
# 上下游　加载、提交与回滚 → descriptor 对比
# 例子与预期　保持原大小改一个字节，仍应被拒绝。
def registered(folder, name, info):  # 核实已登记的单件实物。
    path = folder / name  # 将相对登记名放到指定运行目录。
    require(info.get("sha256") and "size" in info, "Missing evidence: " + name, 21)  # 摘要或大小缺失时不能继续。
    regular(path)  # 排除被换成其他类型的对象。
    require(info == descriptor(path), f"Missing or changed: {name}")  # 实物与完整描述一致才可操作。


# 用途　从锁内读取可信运行状态
# 参数　folder 为运行目录
# 返回与影响　带原回执描述的 RunState
# 上下游　dispatch → 结构、历史及签名核验 → 后续动作
# 例子与预期　目录缺 run.json 报 21，有未完成替换标记则停止混用。
def load_run(folder):  # 从锁内读取可信运行状态。
    path = folder / RECEIPT  # 从所选目录定位唯一回执。
    require(not path.is_symlink(), "Unexpected receipt link")  # 不跟随同名软链。
    require(path.exists(), "Missing run receipt", 21)  # 未生成或已丢失时缺少依据。
    regular(path)  # 读取前先核对象类型。
    marker = folder / ".committing"  # 检查上次是否中断在替换过程。
    require(  # 未解决的事务不得视作完成。
        not marker.exists() and not marker.is_symlink(), "Interrupted commit, isolate directory"  # 失效的链接也可能是异常标记。
    )  # 优先阻止新旧状态混用。
    receipt = descriptor(path)  # 记录读取前的文件身份。
    run = read_json(path)  # 解析顶层回执。
    registered(folder, RECEIPT, receipt)  # 读取后再核文件没有被调换。
    require(  # 首先确认必要信息齐备。
        isinstance(run, dict)  # 只接受结构化对象。
        and all(  # 逐个检查关键键。
            k in run  # 空值与缺键在后续分开核。
            for k in (  # 列出运行恢复最小信息集。
                "run_id",  # 原任务编号。
                "run_type",  # 正式或练习目录。
                "operation",  # 区分复算与首次运行。
                "length_mode",  # 确认坐标及结果的解释方式。
                "stages",  # 辨认已完成的阶段。
                "files",  # 跟踪生成及失效实物。
                "definitions",  # 保持规则版本。
                "revision",  # 辨认练习修订。
                "history",  # 追溯前一份回执。
                "plan",  # 为恢复保留原计划。
                "envelope_sha256",  # 确认整体对象内容。
            )  # 结束关键键集合。
        ),  # 任何一项缺失都应拒绝。
        "Missing run evidence",  # 明确提示运行依据不足。
        21,  # 缺证使用独立退出码。
    )  # 先验存在再验类型。
    # Reject corrupt containers before looking up fields or applying a saved plan.
    require(  # 不能先假定容器结构正确。
        all(isinstance(run[key], dict) for key in ("stages", "files", "plan", "definitions"))  # 要求按键访问的对象确实是字典。
        and isinstance(run["history"], list)  # 历史必须能按序遍历。
        and type(run["revision"]) is int  # 修订号必须是整数。
        and all(  # 检查按阶段才出现的可选段。
            run.get(key) is None or isinstance(run[key], dict)  # 允许未产生的段留空。
            for key in ("summary", "write_input", "input_info", "prepare")  # 包括汇总、输入和写表依据。
        ),  # 防止将错误结构传入后续查找。
        "Invalid receipt structure",  # 给出内容错误原因。
    )  # 此后才可按名称验证。
    require(  # 核对受管对象的全集。
        set(run["stages"]) == set(STAGES) and set(run["files"]) == set(MANAGED),  # 未生成也须有状态登记。
        "Incomplete registration",  # 区分缺登记与登记后丢失。
        21,  # 缺少必要登记返回缺证。
    )  # 再逐项检查真实内容。
    for entry in (*run["stages"].values(), *run["files"].values()):  # 阶段和实物都要求状态。
        require(isinstance(entry, dict) and entry.get("status"), "Missing registration state", 21)  # 空登记不能解释文件为什么不在。
    if run["stages"]["prepare"].get("status") in DONE:  # 已完成准备才需要完整身份。
        require(  # 确认准备依据齐备。
            all(  # 任何遗漏都不可用默认值填补。
                k in run  # 逐字段确认存在。
                for k in (  # 后续步骤使用这些上游值。
                    "prepare",  # 准备规则与路径对象。
                    "prepare_sha256",  # 准备段的独立摘要。
                    "input_sha256",  # 输入原始字节摘要。
                    "input_info",  # 文件大小和修改时间。
                    "unit_count",  # N 决定是否需要模型。
                    "map_count",  # M 用于核计划表总数。
                    "record_count",  # R 决定最终行数。
                )  # 结束准备依据列表。
            ),  # 检查所有键在场。
            "Missing preparation evidence",  # 指出不能继续的具体阶段。
            21,  # 缺证与数值冲突分开。
        )  # 原始身份不可事后补写。
    for name, entry in run["files"].items():  # 检查每个文件的登记说明。
        if entry.get("status") == "present":  # 只有已生成文件应有字节信息。
            require(entry.get("sha256") and "size" in entry, f"Missing digest: {name}", 21)  # 存在声明需要大小和摘要支撑。
    expected = run.pop("envelope_sha256")  # 取出签名避免对象自引用。
    require(expected == signature(run), "Receipt inconsistent")  # 用剔除摘要后的对象重算。
    require(  # 检查类型、模式和修订历史的组合。
        run["run_type"] in ("formal", "review")  # 拒绝未知目录类型。
        and run["length_mode"] in ("direct", "weighted")  # 禁止用未识别模式解释现有产物。
        and len(run["history"]) == max(0, run["revision"] - 1),  # 从第二次修订起逐次记录前版。
        "Receipt identity",  # 定位元信息内部矛盾。
    )  # 加载时保留一份原回执描述。
    bound = RunState(run)  # 内部字段不写回正式格式。
    bound.receipt = receipt  # 提交时用于核对被替换对象。
    return bound  # 只有核过的内容交给调度。


# 用途　识别可以当作上游的阶段
# 参数　run 为运行回执，stage 为当前阶段
# 返回与影响　布尔值
# 上下游　核验或调度 → 判断提交点
# 例子与预期　状态 reused 返回真，invalidated 返回假。
def completed(run, stage):  # 识别可以当作上游的阶段。
    return run["stages"][stage]["status"] in DONE  # 已完成和复用有效，未开始与失效无效。


# 用途　核验指定终点及以前所有依据
# 参数　folder 为运行目录，run 为运行回执，through 为核验终点，monitor 为进度对象，explicit 为是否显式选定，source_json 为来源明细
# 返回与影响　正常结束无返回值
# 上下游　verify、续跑或复算 → 文件检查和结果回读
# 例子与预期　through='encode' 只核到编码，指定 source_json 的写表恢复沿明细验证。
def check(folder, run, through, monitor, explicit=False, source_json=None):  # 核验指定终点及以前所有依据。
    """Validate only the requested prefix. Never invoke a model or modify the source."""  # 核查已存在的结果，不加载模型重算。
    end = STAGES.index(through)  # 终点决定实际检查范围。
    if explicit:  # 单独指定时不能跳过缺少的阶段。
        require(completed(run, through), f"{through}: " + run["stages"][through]["status"], 12)  # 指出所选阶段的实际状态。
    definitions = rules()  # 读取本版的阶段规则摘要。
    names = [f for s in STAGES[: end + 1] for f in FILES[s]]  # 按前缀展开文件槽位。
    monitor.begin("verify." + through, len(names))  # 进度包括未请求的可选文件。
    checked = 0  # 从第一项开始累计。
    try:  # 统一处理缺字段和格式矛盾。
        for stage in STAGES[: end + 1]:  # 依次核对全部上游。
            state = run["stages"][stage]  # 定位当时实际提交的阶段。
            active = completed(run, stage)  # 判断是否有已完成产物。
            if (  # 仅在严格条件下允许跳过模型。
                stage in ("encode", "predict")  # 只有两个模型阶段可以不适用。
                and run["unit_count"] == 0  # 准备后实际无可计算单位。
                and completed(run, "prepare")  # 不能用尚未完成准备冒充零单位。
            ):  # 同时满足才能走特例。
                require(state["status"] == "not_applicable", "Unexpected model stage")  # 该阶段登记也必须明确不适用。
            else:  # 有工作量或处在非模型阶段。
                require(active, f"{stage} required", 12)  # 所依赖的阶段未提交则拒绝。
            if active:  # 只有有效阶段可以比对计算依据。
                require(  # 规则与实际使用文件都须一致。
                    definitions[stage] == state["rules_sha256"]  # 避免新规则解释旧结果。
                    and state["inputs"] == dependencies(run, stage),  # 用本次已登记上游重建输入关系。
                    f"Stale {stage} dependency",  # 说明哪一环已经过期。
                )  # 再逐件校验磁盘实物。
            for name in FILES[stage]:  # 枚举可能存在的文件。
                info = run["files"][name]  # 读取该相对路径的生成状态。
                if info["status"] == "present":  # 曾生成的对象不能随意丢失。
                    registered(folder, name, info)  # 大小、类型、内容同时符合。
                else:  # 其余对象必须满足缺席条件。
                    require(  # 检查已完成阶段是否遗漏必需文件。
                        not active or name in (FRAG, JSONL), f"Missing registration: {name}", 21  # 只有片段及明细可能不导出。
                    )  # 区分正常未请求与材料缺失。
                    require(not (folder / name).exists(), "Unexpected artifact: " + name)  # 防止旧文件混入本次结果。
                checked += 1  # 已检查一个槽位。
                monitor.tick(checked, name)  # 告诉用户当前检查对象。
            if not active:  # 无效阶段不应进一步访问文件。
                continue  # 例如跳过零单位的预测数组。
            n = run["unit_count"]  # N 约束两个矩阵的形状。
            if stage == "prepare":  # 先建立后续核验的记录基础。
                p = run["prepare"]  # 取七字段准备段。
                require(  # 对照自身及顶层依据。
                    run["prepare_sha256"] == signature(p)  # 段内任一字段变化都会改变摘要。
                    and p["map_sha256"] == run["files"][MAP]["sha256"]  # 映射为本次准备实际生成版本。
                    and p["length_mode"] == run["length_mode"]  # 两处模式应相同。
                    and p["input_sha256"] == run["input_sha256"]  # 输入内容身份也应相同。
                    and p["prepare_rules_sha256"] == definitions["prepare"],  # 准备规则与现定义相符。
                    "Preparation evidence",  # 指出准备证据冲突。
                )  # 再看实际映射结构。
                for _ in groups(folder, run, False):  # 单独检查映射时不读特征索引。
                    pass  # 一直消费到尾部计数断言。
            if stage in ("encode", "predict") and "plan" in state:  # 核对各模型阶段实际运行设置。
                receipt = read_json(folder / (F_META if stage == "encode" else P_META))  # 按阶段选择独立回执。
                require(  # 同时比较实际值和它的来源。
                    receipt["plan"] == state["plan"]  # 使用当时生效的资源计划。
                    and receipt["config_source"] == state["config_source"],  # 区分本机默认与命令覆盖。
                    "Stage resource plan",  # 提示配置与回执不一致。
                )  # 不能用恢复时的默认值替代原值。
            if stage == "encode":  # 核编码来源。
                meta = read_json(folder / F_META)  # 读取编码矩阵配套回执。
                require(  # 确保矩阵可回溯到正确输入。
                    meta["inputs"] == state["inputs"]  # 输入摘要集合相同。
                    and meta["rules_sha256"] == definitions[stage]  # 编码版本相同。
                    and meta["run_id"] == state["producer_id"]  # 复算沿用实际产生向量的编号。
                    and run["second_pass"]["sha256"] == run["input_sha256"],  # 第二遍也须完整读到相同字节。
                    "Encoding origin",  # 将错误定位到编码出处。
                )  # 核对实物结构。
                predict_rf.validate_features(folder, n)  # 按 N 和 1536 维检查有限值。
                for _ in groups(folder, run, True):  # 将索引逐条连回映射。
                    pass  # 耗尽迭代以执行尾部检查。
            if stage == "predict":  # 核预测来源。
                meta = read_json(folder / P_META)  # 读取概率文件配套回执。
                require(  # 绑定运行者、定义及上游。
                    meta["inputs"] == state["inputs"]  # 预测使用已登记的特征。
                    and meta["rules_sha256"] == definitions[stage]  # 判定规则身份不变。
                    and meta["run_id"] == state["producer_id"]  # 指向实际产生预测的任务。
                    and meta["features_receipt_sha256"] == sha(folder / F_META),  # 进一步绑定磁盘特征回执。
                    "Prediction origin",  # 指出哪组来源失配。
                )  # 结构核过后再检查数值。
                predict_rf.check_prediction(folder, n)  # 从概率和失败清单重建判定。
            if stage == "aggregate":  # 对照记录级结果。
                require(run.get("summary"), "No aggregate evidence", 21)  # 没有汇总证据时不能默认通过。
                item = run["files"][JSONL]  # 按状态决定是否应有明细。
                if item["status"] == "present":  # 声称有明细时检查其资格。
                    require_detail(run)  # 不能静默切回重算。
                detail = source_json or (folder / JSONL if item["status"] == "present" else None)  # 优先沿用只写表复算的受信来源。
                if run["run_type"] == "review":  # 练习有强制明细约定。
                    require_detail(run)  # 不允许以正式缺省代替练习材料。
                if detail is not None:  # 找到可用的封存明细。
                    replay = partial(trusted_records, folder, run, detail)  # 绑定路径，核验时不调用汇总。
                else:  # 普通正式结果可仅有逻辑摘要。
                    replay = partial(record_stream, folder, run)  # 从已核数组重放对象流。
                if through == "aggregate":  # 单查汇总时要在这里消费。
                    for _ in replay():  # 按原序核完整流。
                        pass  # 不能只取前几条通过。
            if stage == "write":  # 写表复查另从头回读。
                require(  # 先核实当时使用的输入。
                    run["write_input"]["sha256"] == run["summary"]["records_sha256"],  # 写表对象摘要必须等于已核汇总。
                    "Wrong write input",  # 拒绝交付无关表格。
                )  # 再核表内每一行。
                writer.validate_rows(  # 传入可信对象流与真实文件。
                    folder / CSV,  # 读取最终主表。
                    replay(),  # 重放时不沿用耗尽的迭代器。
                    run["record_count"],  # 行数必须等于 R。
                    run["length_mode"],  # 模式约束加权字段的适用性。
                )  # 检查文件尾和双精度回读。
    except KeyError as exc:  # 区分必要字段缺失。
        raise Error(21, f"Missing evidence {exc}") from exc  # 报告具体缺失证据。
    except (ValueError, TypeError, IndexError, csv.Error) as exc:  # 已有证据格式不一致。
        raise Error(20, f"Invalid evidence: {exc}") from exc  # 损坏不降级为缺少。
    monitor.emit()  # 报告核验前缀的结束。


# 用途　按请求做只读复核
# 参数　folder 为运行目录，run 为运行回执，options 为已解析选项，monitor 为进度对象
# 返回与影响　面向终端的字典
# 上下游　dispatch → check → report
# 例子与预期　Z 核全部可用项成功，单独要求不适用的编码则拒绝。
def verify(folder, run, options, monitor):  # 按请求做只读复核。
    if options.input:  # 用户选择结合原文件再核。
        locate(folder, run, options.input)  # 显式路径错误立即停止。
    if options.scope != "all":  # 只验指定前缀。
        check(folder, run, options.scope, monitor, True)  # 严格要求所选阶段适用。
    else:  # 全量复查关注实际已有结果。
        require(completed(run, "prepare"), "No committed preparation", 12)  # 至少有可信准备段。
        last = next(s for s in reversed(STAGES) if completed(run, s))  # 从后向前寻找已完成终点。
        check(folder, run, last, monitor)  # 把该终点之前的依赖一起核对。
        for name, item in run["files"].items():  # 全量另查未登记的遗留实物。
            if item["status"] != "present" and (folder / name).exists():  # 声明缺席却发现同名文件。
                raise Error(20, "Isolate stale file: " + name)  # 要求先隔离异常文件。
        if run["run_type"] == "formal":  # 正式目录应已完整发布。
            require(last == "write", "Unfinished formal run", 12)  # 只做完一半的结果不能当正式通过。
    return report(  # 汇总本次只读动作的实际范围。
        folder,  # 定位受查目录。
        run,  # 传入受查回执。
        stage_states={s: v["status"] for s, v in run["stages"].items()},  # 报告全部阶段当前状态。
        verified=options.scope,  # 保留用户指定范围。
        external_input=bool(options.input),  # 说明有无对照原始文件。
        jsonl=run["files"][JSONL]["status"],  # 明确是否曾导出明细。
    )  # 不会写回被检查目录。


# 用途　保护即将接收文件的路径
# 参数　path 是移动或回滚前预留的规范绝对目标路径，目标必须尚不存在。目标及其父路径都不能是符号链接，悬空链接也拒绝。这里只做检查，不创建目标。
# 返回与影响　无返回值
# 上下游　commit 或回滚 → 移动前检查
# 例子与预期　未登记的同名笔记占位时停止替换。
def _empty_slot(path):  # 保护即将接收文件的路径。
    require(  # 接收目标应为干净位置。
        not path.is_symlink()  # 即使悬空链接也不接收。
        and not any(p.is_symlink() for p in path.parents)  # 父目录也不许指向别处。
        and path.resolve() == path,  # 规范化路径仍应原样。
        "Unsafe target: " + path.name,  # 提示异常目标名。
    )  # 最后再看同名实物。
    require(not path.exists(), "Unmanaged file: " + path.name, 12)  # 同名个人文件不可覆盖。


# 用途　只清理确实移走的旧件
# 参数　backup 为旧件暂存处，moved 为已移走对象，previous 为上次登记
# 返回与影响　无返回值
# 上下游　提交或回滚 → 确认原登记对象 → 清空目录
# 例子与预期　备份中多出个人文件时不会递归删除。
def _clear_backup(backup, moved, previous):  # 只清理确实移走的旧件。
    """Only unlink the old files we moved. Unexpected contents remain isolated."""  # 仅处理本次实际搬走的对象。
    dirs = {backup}  # 收集本次创建的目录。
    for name in moved:  # 按已记录的旧件名查找。
        file = backup / name  # 限制在独立备份区。
        if file.exists() or file.is_symlink():  # 包括悬空链接在内都要审查。
            registered(backup, name, previous[name])  # 删除前再次核对原有内容与类型。
            file.unlink()  # 仅移除核过的当前文件。
        dirs.update(p for p in file.parents if backup in p.parents)  # 记录备份内的父目录。
    for directory in sorted(dirs, key=lambda p: len(p.parts), reverse=True):  # 从最深子目录逐级向上。
        directory.rmdir()  # 非空时失败，避免连带删除额外文件。


# 用途　受锁保护地整组替换产物与回执
# 参数　folder 为运行目录，out 为暂存目录，run 为运行回执，old 为旧文件登记
# 返回与影响　更新 run 对已提交回执的引用
# 上下游　advance 或建立检查点 → 落盘
# 例子与预期　替换 aggregate 会撤下旧 CSV，移动失败则尝试恢复上次完整组。
def commit(folder, out, run, old):  # 受锁保护地整组替换产物与回执。
    """Preflight the entire replacement set before moving any file under the write lock."""  # 开始移动前先核整套变动。
    previous = {k: v for k, v in old.items() if v["status"] == "present"}  # 只把真正存在的旧件当作备份目标。
    if run.receipt is not None:  # 已有回执也要保护。
        previous[RECEIPT] = run.receipt  # 取持锁读取时的实物身份。
    changed = [  # 确定全部变动位置。
        name  # 保留相对路径。
        for name in MANAGED  # 仅枚举本程序管理的白名单。
        if (out / name).is_file()  # 新阶段实际产生的文件。
        or (name in previous and run["files"][name]["status"] != "present")  # 旧下游失效后也需撤走。
    ]  # 结果相同也执行失效规则。
    # Invalidated names may since have been reused by the user. They are not ours.
    for name in MANAGED:  # 考虑已失效槽位另被个人占用。
        if name not in previous and name not in changed:  # 本次不涉及且原先没有登记实物。
            _empty_slot(folder / name)  # 拒绝把同名个人内容混进结果。
    sealed = dict(run, envelope_sha256=signature(run))  # 在对象外层附加整份摘要。
    write_json(out / RECEIPT, sealed)  # 先写到本次暂存目录。
    require(read_json(out / RECEIPT) == sealed, "Receipt write")  # 写后读回比较，失败不动旧结果。
    changed.append(RECEIPT)  # 回执与产物一起提交。
    incoming = {**run["files"], RECEIPT: descriptor(out / RECEIPT)}  # 准备新文件逐件凭证。
    for name in changed:  # 移动第一件之前核完整集合。
        if name in previous:  # 将被替换或撤下的已登记文件。
            registered(folder, name, previous[name])  # 核对旧件的身份、内容与类型。
        else:  # 首次写入的目标。
            _empty_slot(folder / name)  # 确保没有私人文件抢占。
        if incoming[name]["status"] == "present":  # 本次需要放入的实物。
            registered(out, name, incoming[name])  # 同样核实暂存文件。
    marker = folder / ".committing"  # 未清理此标记前禁止读者混用。
    backup = folder / (".previous-" + uuid.uuid4().hex)  # 单独保存上一组文件。
    backup.mkdir()  # 只为本次提交新建。
    write_json(marker, {"backup": backup.name, "names": changed})  # 提前记录对应备份及变动范围。
    journal = descriptor(marker)  # 保存标记身份防止误删。
    moved, placed = [], []  # 分别追踪移走、放入的顺序。
    try:  # 任一移动出错都尝试回滚。
        for name in changed:  # 以受管文件为最小移动单元。
            target = folder / name  # 定位本次最终地址。
            target.parent.mkdir(parents=True, exist_ok=True)  # 新阶段可能新增子目录。
            if name in previous:  # 旧件先移走，不原地覆盖。
                dest = backup / name  # 保留原子目录结构。
                dest.parent.mkdir(parents=True, exist_ok=True)  # 在备份内建立对应父目录。
                _empty_slot(dest)  # 防止备份位置碰撞。
                target.rename(dest)  # 移动原文件保留原字节。
                moved.append(name)  # 记录供逆序恢复。
                registered(backup, name, previous[name])  # 移后确认备份与原登记一致。
            _empty_slot(target)  # 确保接收位置仍为空。
            if incoming[name]["status"] == "present":  # 只交付标记为存在的新件。
                (out / name).rename(target)  # 将核过的文件移入原位。
                placed.append(name)  # 记录供失败时撤回。
                registered(folder, name, incoming[name])  # 对新位置再验一次。
        registered(folder, marker.name, journal)  # 确认事务标记仍属本次。
    except BaseException:  # 包括中断在内都尝试恢复旧组。
        # If rollback itself cannot be completed safely the journal must remain.
        for name in reversed(placed):  # 从最后放入的开始撤回。
            registered(folder, name, incoming[name])  # 不得移动已经被调换的内容。
            _empty_slot(out / name)  # 原暂存位置不能被占用。
            (folder / name).rename(out / name)  # 把本次新件退回。
        for name in reversed(moved):  # 再倒序恢复旧件。
            _empty_slot(folder / name)  # 确认没有其他同名内容。
            (backup / name).rename(folder / name)  # 复原原路径。
        _clear_backup(backup, moved, previous)  # 只移除备份空壳和登记件。
        registered(folder, marker.name, journal)  # 清除标记前最后一次核验。
        marker.unlink()  # 回滚完成后才恢复可读。
        raise  # 保持原错误供上层处理。
    # Do not signal a stable checkpoint before retiring its previous receipt.
    try:  # 提交后仍须安全处理旧件。
        _clear_backup(backup, moved, previous)  # 按白名单收回备份。
    except (Error, OSError) as err:  # 有意外文件时允许保留。
        print(f"{utc()} WARNING retained backup {backup}: {err}", file=sys.stderr)  # 输出留存位置以便人工复查。
    registered(folder, marker.name, journal)  # 确认标记内容未变。
    marker.unlink()  # 新状态可作为下次恢复点。
    run.receipt = incoming[RECEIPT]  # 缓存新回执描述以便后续提交。


# 用途　执行且只提交一个阶段
# 参数　folder 为运行目录，run 为运行回执，stage 为当前阶段，cfg 为生效配置，monitor 为进度对象，override 为显式改址，source_json 为来源明细
# 返回与影响　更新运行对象与目录
# 上下游　handle_review 或自动流程 → 阶段实现 → commit
# 例子与预期　step predict 替换成功后练习有 7 件并等待重新汇总。
def advance(folder, run, stage, cfg, monitor, override=None, source_json=None):  # 执行且只提交一个阶段。
    review = run["run_type"] == "review"  # 练习和正式的修订策略不同。
    prior = run["files"].copy()  # 保留提交前的实物登记。
    pos = STAGES.index(stage)  # 据阶段位置确定哪些下游需要撤回。
    if review:  # 只有练习允许已完成后再调试。
        if run["revision"]:  # 初次准备没有可追溯的旧版。
            run["history"].append(sha(folder / RECEIPT))  # 从第二次起记录上一回执身份。
        run["revision"] += 1  # 只有提交成功才真正写回新编号。
    if pos <= 3:  # 重新计算汇总或其上游。
        run["summary"] = None  # 清除不再适用的汇总。
    if pos <= 1:  # 重新准备或编码会改变第二遍依据。
        run["second_pass"] = None  # 防止复用旧重读记录。
    definitions = rules()  # 取本次实际计算定义。
    if review:  # 练习可逐次调试规则。
        run["definitions"] = definitions  # 登记新版本，已完成上游另验。
    with TemporaryDirectory(dir=folder if review else folder.parent, prefix=".pending-") as name:  # 使用独立暂存目录，失败不动原组。
        out = Path(name)  # 将临时位置传给具体阶段。
        if stage == "prepare":  # 准备先建立后续共用身份。
            prepare(locate(folder, run, override), out, run, monitor)  # 定位原件并完整预检。
        ctx = dict(  # 构造本阶段的公共上下文。
            run_id=run["run_id"],  # 区分产生者和复用者。
            length_mode=run["length_mode"],  # 模式影响单位解释。
            schema_version="1",  # 给回执结构标版本。
            rules_sha256=definitions[stage],  # 保留此阶段定义身份。
            inputs=dependencies(run, stage),  # 记录确实依赖的文件或逻辑流。
            version=contract()[stage]["version"],  # 记录人可读的计算定义版本。
            environment=versions(),  # 列出本次软件环境。
            plan={k: cfg[k] for k in RESOURCE_KEYS},  # 逐项抄录实际生效资源。
            config_source=cfg["config_source"],  # 包括这次指定的配置文件及覆盖。
        )  # 不同阶段可以分开核查。
        n, count = run["unit_count"], run["record_count"]  # 区分单位总数与原始记录数。
        if stage in ("encode", "predict"):  # 这两步才需要模型。
            require(n > 0, "Model stage not applicable", 12)  # 没有工作量时拒绝单独请求。
            ctx["assets"] = [  # 保留本步资产元数据。
                a for a in asset_rows() if ("ntv3/" in a["path"]) == (stage == "encode")  # 按模型阶段划分核准清单。
            ]  # 不把大权重写进回执。
        if stage == "encode":  # 编码前要再次找到原始文件。
            path = locate(folder, run, override)  # 允许显式迁移，同时核对身份。
            ctx.update(  # 扩充编码依据。
                actual_path=str(path),  # 记录本次重读的真实位置。
                input_sha256=run["input_sha256"],  # 绑定预检文件摘要。
                prepare_sha256=run["prepare_sha256"],  # 绑定完整准备定义。
                map_sha256=run["prepare"]["map_sha256"],  # 指定原始单位顺序来源。
            )  # 后续可据此排查换址或错配。
            encode_ntv3.save_features(out, iter_units(path, folder, run), n, cfg, ctx, monitor)  # 按批消费重读流并生成三个特征文件。
            require(run["second_pass"], "Encoder stopped before EOF")  # 提早停止不能通过全文件验证。
            predict_rf.validate_features(out, n)  # 暂存矩阵和索引还须读回。
        elif stage == "predict":  # 预测直接使用现有特征。
            predict_rf.save_prediction(folder, out, n, cfg, ctx, monitor)  # 在临时区写出完整概率包和回执。
            # Validation uses the live upstream index, never an extra delivered copy.
            idx = out / INDEX  # 预测核验也要关联索引。
            idx.parent.mkdir(parents=True, exist_ok=True)  # 单独建临时索引位置。
            shutil.copyfile(folder / INDEX, idx)  # 从有效上游取副本。
            predict_rf.check_prediction(out, n)  # 逐数组核对预测结果。
            idx.unlink()  # 撤去核验用副本，不改变上游原件。
        elif stage == "aggregate":  # 进入记录级汇总。
            monitor.begin("aggregate", count)  # 这里的分母恢复成 R。
            export = review or "record-results" in run["exports"]  # 练习总保留明细，正式只按需保存。
            with (out / JSONL).open("xb") if export else nullcontext() as dst:  # 以二进制保存参与摘要的逐行字节。
                for _ in record_stream(folder, run, monitor, dst):  # 一次消费完整流以形成统计。
                    pass  # 即便不导出也必须读到末尾。
            monitor.emit()  # 显示汇总尾进度。
        elif stage == "write":  # 主表是单独阶段。
            detail = source_json or folder / JSONL  # 优先取已锁定来源的明细。
            if review or source_json or run["files"][JSONL]["status"] == "present":  # 练习、外部复算或主动留存时走此路。
                replay = partial(trusted_records, folder, run, detail)  # 两遍都从同一份可信文件重放。
                kind = "jsonl"  # 回执说明使用了明细。
            else:  # 普通自动运行可没有中间文件。
                replay = partial(record_stream, folder, run)  # 绑定可重新取得的对象流。
                kind = "stream"  # 区分未导出的逻辑流。
            run["write_input"] = {"type": kind, "sha256": run["summary"]["records_sha256"]}  # 保留本次写表使用的摘要。
            writer.publish_csv(out, replay(), replay, count, run["length_mode"], monitor)  # 第一次写出，第二次精确回读。
        for later in STAGES[pos + 1 :]:  # 本阶段成功后再更新失效范围。
            old = run["stages"][later]["status"]  # 先区分旧结果与从未执行。
            status = "invalidated" if old in DONE + ("invalidated",) else "pending"  # 算过的变失效，尚未运行的保持待处理。
            if n == 0 and later in ("encode", "predict"):  # 无单位就没有编码和预测。
                status = "not_applicable"  # 不适用不是尚未执行。
            run["stages"][later] = {"status": status}  # 更新下游阶段状态。
            for item in FILES[later]:  # 传播到该阶段每个受管文件。
                run["files"][item] = {"status": status}  # 这些旧件将由提交逻辑一并处理。
        if stage != "write":  # 尚未写新表。
            run.pop("write_input", None)  # 不能保留旧表的输入依据。
        for item in FILES[stage]:  # 检查当前阶段管理的每件实物。
            if (out / item).exists():  # 临时目录确有生成。
                run["files"][item] = descriptor(out / item)  # 计算本次结果的真实摘要和大小。
            else:  # 没有生成先判断是否允许。
                require(item in (FRAG, JSONL), f"Stage did not write {item}")  # 只有两个按需导出的文件例外。
                status = (  # 进一步区分不适用和未选。
                    "not_applicable"  # 整条模式本来就不提供片段。
                    if item == FRAG and run["length_mode"] == "direct"  # 此状态仅指整条的片段导出。
                    else "not_requested"  # 其余表示本次没要求保存。
                )  # 复查可据此解释缺席。
                run["files"][item] = {"status": status}  # 同步到总文件表。
        run["stages"][stage] = dict(  # 保存本阶段完成凭证。
            status="completed",  # 此步由当前任务实际执行。
            producer_id=run["run_id"],  # 记下实际生产者编号。
            version=ctx["version"],  # 标记定义版本。
            implementation="p0.2",  # 实现版本和计算规则分别记录。
            plan=ctx["plan"],  # 使用生效配置而非最初猜测。
            config_source=ctx["config_source"],  # 允许追踪分步换配置的影响。
            rules_sha256=definitions[stage],  # 本步规则的字节身份。
            inputs=ctx["inputs"],  # 指向实际消费的依据。
            completed_at=utc(),  # 时间统一为 UTC。
            metrics=monitor.metrics(),  # 随回执保留观测数据。
        )  # 还需在持锁状态下完成提交。
        run["flow_status"] = "COMPLETE" if stage == "write" else "INCOMPLETE"  # 只有最终写表后流程才完整。
        run["metrics"] = monitor.metrics()  # 更新运行级采样。
        run["elapsed_s"] = run["prior_elapsed_s"] + run["metrics"]["elapsed_s"]  # 汇合此前有效时间与当前进程时间。
        commit(folder, out, run, prior)  # 文件及回执作为一个阶段提交。


# 用途　保留可识别的输入名及完整唯一编号
# 参数　source 为输入路径，mode 为模式，suffix 为原始唯一编码
# 返回与影响　返回安全的单个目录名，不修改原输入
# 上游 → 下游　allocate → named_id → 工作目录与 run_id
# 例子与预期　序列.fasta.gz 生成以 序列_weighted_ 开头的全新编号。
def named_id(source, mode, suffix):  # 只提取输入名，不把用户目录写进运行编号。
    stem = Path(source).name  # 保留最后一个分量，不能让输入路径决定输出层级。
    if stem.lower().endswith(".gz"):  # 先移除可选的压缩后缀。
        stem = stem[:-3]  # 例如 Q0.fastq.gz 先变成 Q0.fastq。
    if Path(stem).suffix.lower() in {".fa", ".fasta", ".fna", ".fq", ".fastq"}:  # 只移除已知的格式名。
        stem = Path(stem).stem  # 文件名内部的点号和版本号仍然保留。
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in stem)  # 中文和字母数字保留，控制字符和空白改为下划线。
    prefix = safe.encode("utf-8")[:120].decode("utf-8", "ignore").strip("-_.")  # 仅裁短前缀，舍去末尾不完整字符。
    return f"{prefix or 'input'}_{mode}_{suffix}"  # 空名有替代值，时戳与 UUID 永远保留完整。


# 用途　给新任务分配不碰撞的独立位置
# 参数　root 为运行根，mode 为运行模式，review 表示是否练习，source 是新入口的输入路径或 None
# 返回与影响　新目录的绝对路径
# 上下游　dispatch → 建目录 → new_run
# 例子与预期　同一秒发起两次 direct，两个完整 UUID 仍不同。
def allocate(root, mode, review, source=None):  # 新入口额外提供输入名，旧入口继续使用原编号。
    root = root.resolve()  # 创建前把运行根转换为绝对位置。
    require(  # 防止把新任务嵌进别的结果。
        not any((p / RECEIPT).exists() for p in (root, *root.parents)),  # 逐级查看是否已有回执。
        "Output root cannot be within an existing run",  # 提示改用运行根目录。
        12,  # 冲突是目录状态错误。
    )  # 新任务须有独立空间。
    parent = root / ("review" if review else ".work")  # 练习直接进入 review，正式先在工作区。
    require(not parent.is_symlink(), "Working directory cannot be a link", 12)  # 工作区不能借链接逃出指定根。
    parent.mkdir(parents=True, exist_ok=True)  # 父目录允许由多个任务共同创建。
    tag = ("S" if review else "") + mode[0].upper()  # 练习多一个 S，模式取首字母。
    for _ in range(3):  # 限定并发碰撞重试次数。
        name = utc("%Y%m%dT%H%M%SZ") + f"-{tag}-{uuid.uuid4()}"  # UTC 时间便于排序，随机编号降低冲突。
        if source is not None:  # 只给新入口的正式任务增加可读信息。
            name = named_id(source, mode, name)  # 组合后的完整名字就是回执中的运行编号。
        target = root / name if source is not None else root / "results" / name  # 两种布局检查各自的目标。
        if os.path.lexists(target):  # 目录、文件和失效链接均不可覆盖。
            continue  # 重新生成完整编号。
        try:  # 最终以独占创建结果为准。
            (parent / name).mkdir()  # 这里不允许目录早已存在。
            return parent / name  # 成功即确立本次运行编号。
        except FileExistsError:  # 其他进程可能刚抢到同名目录。
            continue  # 不覆盖，换号重试。
    raise Error(12, "Run identifier collision")  # 反复碰撞后明确拒绝。


# 用途　在首次执行之前构造运行计划
# 参数　folder 为运行目录，opts 为入口参数，cfg 为生效配置，mode 为运行模式，review 表示是否练习，source 是新入口的输入路径或 None
# 返回与影响　未完成的 RunState
# 上下游　dispatch → checkpoint 或练习首次准备
# 例子与预期　新练习从 revision=0 开始，首次提交后为 1。
def new_run(folder, opts, cfg, mode, review):  # 在首次执行之前构造运行计划。
    return RunState(  # 初始化尚未提交的运行对象。
        schema_version="1",  # 声明整体回执格式。
        run_id=folder.name,  # 目录名和任务编号绑定。
        length_mode=mode,  # 本次任务只允许一个模式。
        revision=0 if review else 1,  # 练习初始修订留给首个成功步骤。
        operation="step" if review else ("recompute" if opts.source else "run"),  # 区分分步、复算和首次。
        source_run_id=None,  # 核实来源后才填入旧编号。
        run_type="review" if review else "formal",  # 决定是否允许练习替换。
        history=[],  # 首版没有前置回执。
        actual_path=str(Path(opts.input).resolve()) if opts.input else None,  # 新输入记录为绝对路径，复用稍后继承。
        exports=opts.export,  # 按当前指令确定额外导出。
        definitions=rules(),  # 保存各阶段规则摘要。
        plan={k: cfg[k] for k in RESOURCE_KEYS},  # 恢复时按最初资源计划校验。
        environment=versions(),  # 登记实际安装版本。
        flow_status="INCOMPLETE",  # 最终写表前不冒充完成。
        created_at=utc(),  # 记录 UTC 创建时刻。
        prior_elapsed_s=0,  # 首次没有已用时间。
        elapsed_s=0,  # 提交时更新实测耗时。
        files={k: {"status": "pending"} for k in MANAGED},  # 文件全部从尚未生成开始。
        summary=None,  # 目前没有可信汇总。
        stages={k: {"status": "pending"} for k in STAGES},  # 五个阶段从同一起点开始。
        unit_count=None,  # 未知不能擅自认作零。
    )  # 稍后用真实输入补齐。


# 用途　单独提交恢复点
# 参数　folder 为运行目录，run 为运行回执
# 返回与影响　无返回值
# 上下游　首次正式运行或复算 → commit → 后续阶段
# 例子与预期　只写表复算先记录复用汇总的依据，再开始写表。
def checkpoint(folder, run):  # 单独提交恢复点。
    with TemporaryDirectory(dir=folder) as tmp:  # 临时保存本次运行信息。
        commit(folder, Path(tmp), run, run["files"])  # 即使只更新回执也走同一保护。


# 用途　整理一次命令的终端摘要
# 参数　folder 为运行目录，run 为运行回执，extra 为补充项
# 返回与影响　可序列化字典
# 上下游　verify、练习或正式发布 → cli.main
# 例子与预期　Z 正式发布的 files=3，unit_count=0。
def report(folder, run, **extra):  # 整理一次命令的终端摘要。
    if run.get("summary"):  # 未汇总的练习没有记录级统计。
        counts = run["summary"]["records"]  # 读取五种终态的计数。
        if counts["failed"] or counts["incomplete"] or run["unit_count"] == 0:  # 有失败、不完整或无可算单位时提醒。
            print(  # 警告与机器回执分流。
                f"{utc()} WARNING units={run['unit_count']} records={compact(counts)}",  # 附实际规模和状态便于判断。
                file=sys.stderr,  # 不污染最终 JSON。
            )  # 记录异常没有直接等同命令失败。
    return dict(  # 返回当前目录的摘要。
        directory=str(folder),  # 下一条命令可直接用此路径。
        run_id=run["run_id"],  # 跨动作追溯同一任务。
        revision=run["revision"],  # 显示最新一次练习提交。
        record_count=run["record_count"],  # R 是 CSV 目标行数。
        unit_count=run["unit_count"],  # N 是有效特征行数。
        map_count=run["map_count"],  # M 是映射行数。
        flow_status=run["flow_status"],  # 区分命令成功与流程完成。
        mode=run["length_mode"],  # 指出解释列值所用模式。
        summary=run.get("summary"),  # 没有汇总时返回空。
        files=1 + sum(f["status"] == "present" for f in run["files"].values()),  # 计入总回执及确实存在的受管文件。
        **extra,  # 核验动作额外给出范围等事实。
    )  # 由统一入口写到标准输出。


# 用途　确保恢复没有换计算条件
# 参数　run 为运行回执，cfg 为生效配置
# 返回与影响　无返回值
# 上下游　dispatch → 运行环境与原计划复查
# 例子与预期　已保存批量为 1，改用批量 2 的配置将拒绝续跑。
def resume_plan(run, cfg):  # 确保恢复没有换计算条件。
    require(run["definitions"] == rules(), "Definitions changed, recompute", 12)  # 规则变化应走复算。
    require(all(k in run["plan"] for k in RESOURCE_KEYS), "Missing resource plan", 21)  # 缺少初始资源依据不能续跑。
    require(all(run["plan"][k] == cfg[k] for k in RESOURCE_KEYS), "Plan conflict", 12)  # 本机条件须符合任务计划。
    require("environment" in run and "elapsed_s" in run, "Missing restart evidence", 21)  # 核对环境和累计耗时依据是否齐备。
    require(  # 先排除损坏时间。
        isinstance(run["elapsed_s"], (int, float)) and run["elapsed_s"] >= 0, "Invalid elapsed time"  # 消耗时间必须非负。
    )  # 不要把故障停顿算入计算。
    require(run["environment"] == versions(), "Runtime changed, recompute", 12)  # 环境差异须另行处理。


# 用途　检查明细是否具备写表资格
# 参数　run 为运行回执
# 返回与影响　无返回值
# 上下游　写表、复算或核验 → trusted_records
# 例子与预期　未导出明细的普通正式结果不能作为只写表来源。
def require_detail(run):  # 检查明细是否具备写表资格。
    item = run["files"][JSONL]  # 读明细文件槽位。
    require(item.get("status"), "Missing JSONL registration", 21)  # 缺登记时不能判断是否曾导出。
    if completed(run, "aggregate") and run["run_type"] == "review":  # 练习完成汇总后必须有文件。
        require(item["status"] == "present", "Missing practice JSONL registration", 21)  # 区别必要材料缺失。
    require(item["status"] == "present", "No exported detail, start at aggregate", 12)  # 正式入口也只接受确已导出的明细。
    summary = run.get("summary") or {}  # 读取汇总时封存的统计。
    require(  # 既要有明细摘要又要有量化依据。
        item.get("sha256")  # 文件表中的实物身份。
        and summary.get("records_sha256")  # 汇总阶段的逻辑流身份。
        and all(k in summary for k in ("records", "failed_units", "successful_units")),  # 需要原始和单位两层统计。
        "Missing JSONL evidence",  # 提示缺失的明细资格。
        21,  # 缺少必要证据的独立类别。
    )  # 具备依据后再比较内容。
    require(item["sha256"] == run["summary"]["records_sha256"], "Untrusted detail")  # 防止另一份同名明细冒用。


# 用途　在新任务保留复用来源而不改原记录
# 参数　parent 为来源回执，name 为阶段名
# 返回与影响　独立阶段字典
# 上下游　reuse 或恢复核对 → 新阶段登记
# 例子与预期　已完成阶段转为 reused，零单位的编码仍是不适用。
def reused_stage(parent, name):  # 在新任务保留复用来源而不改原记录。
    state = parent["stages"][name].copy()  # 先复制元数据，不改来源。
    if state["status"] in DONE:  # 只有有效阶段能登记复用。
        state.update(status="reused", source_run_id=parent["run_id"])  # 保留原生产者并补直接来源。
    return state  # 不适用状态如实沿用。


# 用途　识别只写表复算断点并先取得原明细
# 参数　run 为运行回执，locks 为锁上下文，monitor 为进度对象
# 返回与影响　外部可信明细路径或普通恢复的 None
# 上下游　dispatch 恢复 → 锁定来源 → check 和 finish
# 例子与预期　中断在写表已提交处时仍核原 JSONL，原目录缺失报 21。
def resume_detail(run, locks, monitor):  # 识别只写表复算断点并先取得原明细。
    """Bind a write-only restart to the original export before validating any prefix."""  # 明细先锁后核，全程不重做业务汇总。
    aggregate_state = run["stages"]["aggregate"]  # 查询汇总是否由别的执行提供。
    reused = aggregate_state["status"] == "reused"  # 读取复用标记。
    start = run.get("from_stage")  # 新版回执另有明确复算起点。
    # Older receipts have no explicit start. Only write reuses aggregate.
    write_kind = (run.get("write_input") or {}).get("type")  # 写完未发布时还可核输入种类。
    external = write_kind == "jsonl" and run["files"][JSONL]["status"] != "present"  # 本次未导出却读取了明细意味着外部输入。
    if not (  # 多处信号任一存在均须核明细。
        reused  # 已提交复用汇总。
        or start == "write"  # 显式要求只写表。
        or "detail_origin" in run  # 已有外部来源定位。
        or "source_run_id" in aggregate_state  # 阶段内还留有直接来源。
        or external  # 检查旧版的写入依据。
    ):  # 仅在全部不涉及时按普通恢复。
        return None  # 普通任务保持原有恢复行为。
    require("exports" in run, "Missing export plan", 21)  # 只写表也必须有明确导出计划。
    require(  # 多种身份线索要相互一致。
        run["operation"] == "recompute"  # 只能来自主动复算。
        and start in (None, "write")  # 兼容未记录起点的旧版。
        and reused  # 汇总必须已经由原任务提供。
        and run["files"][JSONL]["status"] == "not_requested"  # 不将读取的原明细作为本次导出。
        and run.get("exports") == [],  # 本次不能额外生成上游文件。
        "Conflicting write-only plan",  # 冲突时不得自动扩大复算范围。
    )  # 开始核查可信位置。
    location = run.get("detail_origin")  # 仅使用登记的来源目录。
    require(  # 确认有重放所需的完整依据。
        isinstance(location, str)  # 位置必须是字符串。
        and location  # 拒绝空地址。
        and run.get("source_run_id")  # 需要原任务身份。
        and run.get("source_receipt_sha256")  # 还要有原回执的完整摘要。
        and aggregate_state.get("source_run_id")  # 复用阶段也要指向来源。
        and run.get("summary"),  # 本地工作区保留原汇总凭证。
        "Missing write-only source evidence",  # 缺任何证据都不能偷偷重新汇总。
        21,  # 给出缺证类退出码。
    )  # 验证具体目录前先检查声明。
    origin = Path(location)  # 按原记录解析绝对路径。
    require(  # 拒绝可歧义的路径。
        "\x00" not in location and origin.is_absolute() and not origin.is_symlink(),  # 限制空字符和异常路径形式。
        "Invalid detail origin",  # 明确报告定位错误。
    )  # 再确认真实目录存在。
    require(origin.exists(), "Missing original source directory", 21)  # 缺少来源按缺证处理。
    require(origin.is_dir() and origin.resolve() == origin, "Invalid source directory")  # 防止目录被换成链接。
    try:  # 处理检查后目录消失的情况。
        locks.enter_context(lock(origin, False))  # 持有共享锁直到整个发布流程结束。
    except FileNotFoundError as exc:  # 捕获并发移走导致的缺失。
        raise Error(21, "Missing original source directory") from exc  # 保留原始错误链。

    parent = load_run(origin)  # 在保护区内再次读原回执。
    require(parent.get("flow_status"), "Missing source state", 21)  # 确认有正式完成标识。
    require(  # 明细只能取自可交付正式结果。
        parent["run_type"] == "formal"  # 练习不能当作正式复算起点。
        and parent["flow_status"] == "COMPLETE"  # 不允许半成品成为来源。
        and completed(parent, "write"),  # 必须完成原写表。
        "Require completed formal source",  # 明确来源资格不满足。
        12,  # 目录状态不支持该操作。
    )  # 核对是否真的导出过明细。
    require_detail(parent)  # 原任务必须有可信明细登记。
    require(  # 再验任务身份没有被替换。
        parent.receipt["sha256"] == run["source_receipt_sha256"]  # 校验原回执全部字节。
        and parent["run_id"] == run["source_run_id"] != run["run_id"],  # 来源编号对应且与本次不同。
        "Write-only source changed",  # 拒绝同名异任务。
    )  # 核对复制到工作区的上下文。
    for key in (  # 逐个比较两边共有字段。
        "length_mode",  # 运行模式。
        "input_sha256",  # 原始字节身份。
        "prepare_sha256",  # 准备规则和映射身份。
        "record_count",  # 原记录总数。
        "map_count",  # 映射总行数。
        "unit_count",  # 特征矩阵高度。
        "summary",  # 封存的汇总与明细摘要。
    ):  # 这些都不能在恢复时重建替代。
        require(key in parent and key in run, f"Missing source context: {key}", 21)  # 缺字段和不一致要分开。
        require(parent[key] == run[key], f"Source context changed: {key}")  # 检测内容变化。
    for stage in STAGES[:-1]:  # 只复用了写表以前的阶段。
        require(run["stages"][stage] == reused_stage(parent, stage), f"Reused {stage} changed")  # 重新推导预期复用标记。
        for name in FILES[stage]:  # 逐件核对本地副本的登记。
            if name not in (FRAG, JSONL):  # 排除未随正式复算复制的导出物。
                require(run["files"][name] == parent["files"][name], f"Wrong copy: {name}")  # 核对两端实物身份一致。
    if completed(run, "write"):  # 若写表已经提交。
        require(run.get("write_input"), "Missing write input", 21)  # 还需要当时的写表输入依据。
        require(run["write_input"].get("type") == "jsonl", "Unexpected write input")  # 不能换用新算的流。
    detail = origin / JSONL  # 从原目录只读取明细。
    check(origin, parent, "aggregate", monitor, source_json=detail)  # 在核本地之前先完成来源核验。
    return detail  # 把同一条可信路径传给后续所有动作。


# 用途　向新任务完整复制获准复用的上游
# 参数　source 为原始来源，parent 为来源回执，folder 为运行目录，run 为运行回执，start 为复算起点，monitor 为进度对象，override 为显式改址
# 返回与影响　只写表时返回原明细路径，其余为 None
# 上下游　dispatch → 核来源 → checkpoint
# 例子与预期　从 predict 开始会复制映射和编码组，不复制旧预测和 CSV。
def reuse(source, parent, folder, run, start, monitor, override):  # 向新任务完整复制获准复用的上游。
    pos = STAGES.index(start)  # 复算起点之前的前缀可复用。
    require(  # 确保取自独立合格正式目录。
        parent["flow_status"] == "COMPLETE" and parent["run_type"] == "formal",  # 只接受已经完成的正式结果。
        "Require completed formal source",  # 指出来源资格。
        12,  # 不把练习当正式任务。
    )  # 先核资格再读上游。
    if start == "write":  # 本次只写表就不再生成明细。
        require_detail(parent)  # 不得以重做汇总代替所缺输入。
    if pos:  # 非准备起点有实际前缀。
        check(source, parent, STAGES[pos - 1], monitor)  # 核到重新计算阶段的前一步。
    run.update(  # 新任务继承必要的身份信息。
        source_run_id=parent["run_id"],  # 保留原运行号。
        source_receipt_sha256=parent.receipt["sha256"],  # 锁定复算当时的源回执。
        from_stage=start,  # 明确本次从哪一步重新执行。
        input_sha256=parent["input_sha256"],  # 上游原文件的内容身份。
        input_info=parent["input_info"],  # 用原文件元信息快速筛查。
        actual_path=parent["actual_path"],  # 尚未显式改址则沿用原定位。
    )  # 不改变源回执中的历史路径。
    if pos < 2 or override:  # 准备、编码或显式迁移需要原件。
        run["actual_path"] = str(locate(source, parent, override, True))  # 按原身份复核新位置。
    if pos:  # 复用准备时保留其所有统计。
        for key in ("prepare", "prepare_sha256", "record_count", "map_count", "unit_count"):  # 拷贝准备段及 R、M、N 等必要依据。
            run[key] = parent[key]  # 原始准备信息不因复算换号。
    if pos > 1:  # 编码是已复用的前置步骤。
        run["second_pass"] = parent["second_pass"]  # 保留完整二次读取证据。
    if pos > 3:  # 只有只写表才复用原汇总。
        run["summary"] = parent["summary"]  # 直接沿用其明细身份。
    names = []  # 建立要真正复制的文件名清单。
    for stage in STAGES[:pos]:  # 只取早于起点的阶段。
        run["stages"][stage] = reused_stage(parent, stage)  # 标记阶段来源保留原生产者。
        for name in FILES[stage]:  # 按各阶段文件组挑选。
            if name in (FRAG, JSONL):  # 排除可选片段和逐条明细。
                status = (  # 不让新目录宣称生成了旧导出。
                    "not_applicable"  # 整条模式不会产生片段。
                    if name == FRAG and run["length_mode"] == "direct"  # 只在整条的片段槽位用不适用。
                    else "not_requested"  # 其余可选项没有被本次请求。
                )  # 这两个文件不进入复制队列。
                run["files"][name] = {"status": status}  # 更新新任务中的生成状态。
            else:  # 普通必要上游沿用实物描述。
                run["files"][name] = parent["files"][name]  # 复制原有登记。
                if run["files"][name]["status"] == "present":  # 只取确实存在的文件。
                    names.append(name)  # 零单位时不会复制模型文件。
    size = sum(run["files"][name]["size"] for name in names)  # 总计必须完整复制的字节。
    estimate = size + parent["unit_count"] * 16000 + parent["record_count"] * 8192 + 1048576  # 同时预留后续计算和输出空间。
    space(folder, estimate)  # 先验磁盘容量。
    run.update(copy_bytes=size, estimated_bytes=estimate, reused_files=names)  # 记录估算与实际复制规模。
    monitor.begin("copy", size)  # 本阶段进度分母为字节。
    count = 0  # 只累计成功核过的内容。
    for name in names:  # 逐件复制不链接原结果。
        (folder / name).parent.mkdir(parents=True, exist_ok=True)  # 按原相对位置建父目录。
        shutil.copyfile(source / name, folder / name)  # 写出独立副本。
        registered(folder, name, run["files"][name])  # 副本立即比对原登记。
        count += run["files"][name]["size"]  # 按登记大小累加复制进度。
        monitor.tick(count, name)  # 提示当前完成的文件。
    if start == "write":  # 只写表还需保存明细位置。
        run["detail_origin"] = str(source)  # 恢复也要回到原目录核验。
        return source / JSONL  # 向后传可信路径而非新导出。
    return None  # 其余路径由后续阶段自行生成。


# 用途　保留整体失败的原因与位置
# 参数　folder 为运行目录，exc 为原始异常，monitor 为进度对象
# 返回与影响　尽力写入 failure.json
# 上下游　调度异常 → 工作目录和标准错误
# 例子与预期　遇到输入边界错误时登记当时阶段及退出码，正式目录不发布。
def record_failure(folder, exc, monitor):  # 保留整体失败的原因与位置。
    code = error_code(exc)  # 先保留原异常的命令类别。
    print(f"{utc()} ERROR work={folder} code={code} {exc}", file=sys.stderr)  # 即使写盘失败终端仍能找到工作区。
    try:  # 报告失败不能覆盖最初异常。
        with TemporaryDirectory(dir=folder) as tmp:  # 先在工作区暂存报告。
            path = Path(tmp) / "failure.json"  # 和正式主表文件分离。
            write_json(  # 写完才替换旧诊断。
                path,  # 目标为临时文件。
                dict(  # 保留一次独立失败的关键信息。
                    timestamp=utc(),  # 记录实际发生时间。
                    stage=monitor.phase,  # 指出停在哪个操作。
                    code=code,  # 进程级错误类别。
                    status="failed",  # 不等同于单条记录失败。
                    cause=str(exc),  # 留存底层原因。
                    metrics=monitor.metrics(),  # 记录当时观测的资源与耗时。
                ),  # 不在失败报告重复输入正文。
            )  # 确保文件已完整写出。
            path.replace(folder / "failure.json")  # 原子换入最新报告。
    except Exception:  # 例如空间耗尽时可能写不成。
        print("WARNING cannot write failure report", file=sys.stderr)  # 此时以标准错误里的原因为准。


# 用途　从第一个尚未完成的阶段推进到发布
# 参数　folder 为运行目录，run 为运行回执，cfg 为生效配置，monitor 为进度对象，override 为显式改址，detail 为当前细节或明细
# 返回与影响　成功发布的终端摘要
# 上下游　dispatch → advance、check → report
# 例子与预期　写表已提交时不会再写一次，复查仍须通过。
def finish(folder, run, cfg, monitor, override, detail):  # 从第一个尚未完成的阶段推进到发布。
    for stage in STAGES:  # 从准备到写表顺序检查。
        if completed(run, stage) or run["stages"][stage]["status"] == "not_applicable":  # 已完成、已复用或不适用的步骤。
            continue  # 不重复已有有效计算。
        advance(folder, run, stage, cfg, monitor, override if stage == "encode" else None, detail)  # 仅执行缺少的适用阶段。
    check(folder, run, "write", monitor, source_json=detail)  # 最终发布前逐项验证，保留同一可信输入。
    require(  # 阻止意外材料随结果发布。
        not any(  # 任一未知实物都会中止交付。
            p.is_file() and str(p.relative_to(folder)) not in (*MANAGED, RECEIPT, "failure.json")  # 只允许受管文件及已知运行信息。
            for p in folder.rglob("*")  # 检查整个工作目录。
        ),  # 目录本身不计文件数。
        "Unexpected working artifacts, isolate before publication",  # 要求先处理未知内容。
    )  # 可发布后再定位正式位置。
    root = folder.parent.parent  # 从原始工作目录找到根，不采用恢复当天的默认设置。
    parent = root if run.get("layout") == "named" else root / "results"  # 旧回执没有 layout，照旧交付。
    target = parent / run["run_id"]  # 成功目录与回执使用完全相同的名字。
    target.parent.mkdir(parents=True, exist_ok=True)  # 不同任务可共用正式父目录。
    require(not os.path.lexists(target), "Formal result exists", 12)  # 交付前再次检查目标是否被占用。
    (folder / "failure.json").unlink(missing_ok=True)  # 成功后不带入旧失败报告。
    folder.rename(target)  # 完整工作区一次移动到交付位置。
    return report(target, run)  # 报告新位置供后续核验。


# 用途　保护已有练习结果并只执行请求步骤
# 参数　folder 为运行目录，run 为运行回执，opts 为入口参数，cfg 为生效配置，monitor 为进度对象
# 返回与影响　当前修订的摘要
# 上下游　step 加来源 → 核前缀 → advance
# 例子与预期　完整练习执行 aggregate 替换，成功后 8 件，不自动重写 CSV。
def handle_review(folder, run, opts, cfg, monitor):  # 保护已有练习结果并只执行请求步骤。
    require(run["run_type"] == "review", "Only practice directories allow step", 12)  # 练习覆盖必须限制在练习。
    stage = opts.step  # 使用所选步骤，不串跑下游。
    if stage in ("encode", "predict"):  # 只有模型步骤依赖 N 为正。
        require(run.get("unit_count"), "No computable units for this stage", 12)  # 零单位跳到汇总。
    require(  # 检查是否明确授权替换当前步。
        completed(run, stage) == opts.replace,  # 首次不能要求替换，已有结果须显式替换。
        "Pass --replace only for an already committed stage",  # 不另加交互确认。
        12,  # 不符合时拒绝当前动作。
    )  # 未改动任何文件。
    if stage == "prepare":  # 重新准备仍须保持原输入。
        locate(folder, run, opts.input, True)  # 强制按字节检查，防同名掉换。
        run["exports"] = opts.export  # 本次未选片段时让旧导出失效。
    else:  # 其余步骤须有全部必要上游。
        if stage == "write":  # 独立写表直接读取本次练习明细。
            require_detail(run)  # 先确认汇总文件具备资格。
        check(folder, run, STAGES[STAGES.index(stage) - 1], monitor)  # 核验到当前步骤的前一步。
    run["prior_elapsed_s"] = run["elapsed_s"]  # 记录上次已提交的有效耗时。
    advance(folder, run, stage, cfg, monitor, opts.input)  # 只推进一个明确请求的阶段。
    return report(folder, run)  # 提交完成就停，后续由使用者选择。


# 用途　按动作区分新建、续跑、核验和练习
# 参数　opts 为入口参数，cfg 为生效配置，monitor 为进度对象
# 返回与影响　所选动作的回执字典
# 上下游　cli.main → 分流并管理锁 → 报告
# 例子与预期　step read 直接读取无目录，step prepare 创建含两件的目录。
def dispatch(opts, cfg, monitor):  # 按动作区分新建、续跑、核验和练习。
    action = opts.action  # 一级动作决定共享锁或写锁。
    review = action == "step"  # 分步练习可复用同一目录。
    if review and opts.step == "read":  # 独立读取没有运行编号。
        return reader.inspect_input(opts.input, opts.row_index, monitor)  # 只给终端摘要，不创建默认产物。
    with ExitStack() as locks:  # 统一管理目标及来源两把锁。
        source = None  # 首次任务不依赖既有目录。
        mode = opts.mode  # 新建时采用显式模式。
        if opts.source:  # 带来源时先读历史信息。
            source = Path(opts.source).resolve()  # 规范化相对目录。
            require(source.is_dir(), "Source not found", 21)  # 来源不存在时报告缺证。
            locks.enter_context(lock(source, review or action == "resume"))  # 复查与复算共享读，练习及恢复独占。
            old = load_run(source)  # 在锁内读取当前可信状态。
            mode = old["length_mode"]  # 后续沿用首次确认的模式。
        if "fragments" in opts.export:  # 仅加权可额外导出片段。
            require(mode == "weighted", "Fragments require weighted", 2)  # 继承模式时也要检查选项组合。
        if action == "verify":  # 只读复查到此分流。
            return verify(source, old, opts, monitor)  # 直接返回，不创建新结果。
        if review and source:  # 对现有练习执行下一步。
            return handle_review(source, old, opts, cfg, monitor)  # 由练习专用逻辑控制替换范围。
        if action == "resume":  # 恢复必须保持原始任务身份。
            folder, run = source, old  # 使用现有工作区和编号。
            require(  # 从三个方面确认可以续跑。
                folder.parent.name == ".work"  # 仅从工作区恢复。
                and run["run_type"] == "formal"  # 不把练习当正式中断任务。
                and folder.name == run["run_id"],  # 目录名必须与内部身份一致。
                "Resume requires the original .work run",  # 拒绝在发布结果上续跑。
                12,  # 目录状态错误。
            )  # 核实恢复配置来源。
            if not opts.config:  # 没有另指定配置。
                cfg.update(run["plan"])  # 使用已保存的实际计划。
                cfg["config_source"]["resources"] = "resume.plan"  # 明确记录恢复依据。
            elif "device" not in cfg["config_source"].get("keys", []) and "device" in run["plan"]:  # 显式配置文件若省略设备，也保留旧任务的实际选择。
                cfg["device"] = run["plan"]["device"]  # 只回填设备，其他资源仍按原规则核对。
            resume_plan(run, cfg)  # 禁止更换规则、环境或计算条件。
            monitor.prior = run["elapsed_s"]  # 累计有效时长从已有记录继续。
            detail = resume_detail(run, locks, monitor)  # 只写表断点必须在任何回放之前锁定明细。
            last = next((s for s in reversed(STAGES) if completed(run, s)), None)  # 找到最后一个有效提交点。
            if last:  # 有可用检查点才检查上游。
                check(folder, run, last, monitor, source_json=detail)  # 把外部可信明细传入，防止误调汇总。
            if opts.input:  # 若明确指定迁移文件。
                reader.source_info(Path(opts.input))  # 先确认显式路径有效，不回退。
            original = run.get("input_sha256")  # 取中断前已保存的原始身份。
            evidence = run.get("input_info") or {}  # 原文件元信息单独提供旁证。
            require(  # 缺证时不能拿当前文件补作原始身份。
                isinstance(original, str)  # 摘要必须是字符串。
                and len(original) == 64  # 检查固定宽度。
                and "size" in evidence  # 文件大小应已登记。
                and "mtime_ns" in evidence  # 还需有高精度修改时间。
                and evidence.get("sha256"),  # 文件事实也必须包含原摘要。
                "No trustworthy input identity. Start a new run.",  # 准备尚未完成且身份未知时只能新建。
                21,  # 缺少恢复证据。
            )  # 再比较两处身份。
            require(evidence["sha256"] == original, "Inconsistent input identity")  # 两处不符视为损坏。
            if (  # 判断本次是否需要再次定位。
                opts.input  # 用户显式重定位总是要验证。
                or not completed(run, "encode")  # 尚需编码时可能要重读。
                and (run["unit_count"] != 0 or not completed(run, "aggregate"))  # 零单位且已准备时可免重复读取。
            ):  # 两条件按逻辑组合。
                run["actual_path"] = str(locate(folder, run, opts.input, True))  # 按实际使用位置更新本次记录。
            run["prior_elapsed_s"] = run["elapsed_s"]  # 继承已经花费的有效时间。
            run["resumed_at"] = utc()  # 留存本次恢复时刻。
        else:  # 其他需要新任务的动作。
            if source:  # 已有来源即正式主动复算。
                require(old["run_type"] == "formal", "Recompute requires a formal source", 12)  # 练习路径不能混入正式来源。
                if old["unit_count"] == 0:  # 完整记录可能没有可计算单位。
                    require(  # 不能从不适用阶段开始。
                        opts.from_stage not in ("encode", "predict"), "Stage not applicable", 12  # 零单位排除编码和预测起点。
                    )  # 保留准备、汇总、写表路径。
            named = action == "predict"  # 仅新建的完整预测采用新的目录约定。
            base = cfg["run_root"]  # 先保留用户配置或原入口的默认值。
            if named and "run_root" not in cfg["config_source"].get("keys", ()):  # 未显式指定根才使用新默认。
                base = "outputs"  # 不迁移已有结果。
            root = Path(opts.out_dir) if opts.out_dir else path_for(base)  # 命令行的输出根优先。
            folder = allocate(root, mode, review, opts.input if named else None)  # 同名任务也各有独立工作区。
            locks.enter_context(lock(folder, True))  # 持续独占本次新目录。
            run = new_run(folder, opts, cfg, mode, review)  # 记录环境、模式与初始计划。
            if named:  # 新标记不改变历史回执及旧接口。
                run["layout"] = "named"  # 将布局纳入回执摘要，恢复时不靠目录名猜测。
            detail = None  # 默认没有外部写表输入。
            if review:  # 首次分步建立练习目录。
                try:  # 保护首次准备失败的诊断。
                    advance(folder, run, "prepare", cfg, monitor, opts.input)  # 仅准备映射及统一回执。
                    return report(folder, run)  # 成功后返回两件结果的位置。
                except Exception as exc:  # 首次练习失败单独留证。
                    record_failure(folder, exc, monitor)  # 记录阶段和原因。
                    raise  # 向入口传回原错误。
            try:  # 正式提交第一份可信恢复点。
                if source:  # 如果要求主动复算。
                    detail = reuse(source, old, folder, run, opts.from_stage, monitor, opts.input)  # 核来源并实际复制允许的上游。
                checkpoint(folder, run)  # 复用信息也要在计算前提交。
            except Exception as exc:  # 保存前出现问题时不发布。
                record_failure(folder, exc, monitor)  # 保留工作区诊断。
                raise  # 保持原有错误类别。
        try:  # 正式新建和恢复共用结束逻辑。
            return finish(  # 完成所有尚需执行的阶段。
                folder, run, cfg, monitor, opts.input if action == "resume" else None, detail  # 保留原文件参数与只写表的来源路径。
            )  # 成功后给出正式结果目录。
        except Exception as exc:  # 最后核验也可能失败。
            record_failure(folder, exc, monitor)  # 保留最近可信进度和本次原因。
            if action == "predict" and run.get("input_sha256") and not (folder / ".committing").exists():  # 只能尝试恢复已有可信输入的任务。
                command = shlex.join(["python", "scripts/cli.py", "resume", "--source", str(folder)])  # 引用本次工作区，不猜最近目录。
                print(f"排除故障并保留原计划后可尝试恢复：{command}", file=sys.stderr)  # 实际恢复仍由原有验证决定。
            raise  # 由统一入口决定最终退出码。
