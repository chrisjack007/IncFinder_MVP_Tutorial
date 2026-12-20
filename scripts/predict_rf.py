"""Checked two-stage inference. Positions in all arrays are feature_index values."""  # 所有概率与标记用同一特征行号定位。

import gc  # 阶段结束回收模型及映射。
import resource  # 查询进程同时可打开的文件数。
import struct  # 按小端读取成员头中的可变长度。
import zipfile  # 定位 NPZ 中每个数组的起点。
from tempfile import TemporaryDirectory  # 预测结束自动回收中转文件。

import numpy as np  # 操作矩阵、缺失掩码及磁盘映射。
from common import (  # 引入三个文件组共用的路径和核验工具。
    F_META,  # 编码阶段回执。
    FEATURES,  # 磁盘特征矩阵位置。
    INDEX,  # 行号与单位名映射文件。
    INDEX_FIELDS,  # 固定的索引列顺序。
    P_META,  # 预测回执位置。
    PROBS,  # 七数组容器位置。
    Error,  # 向入口携带失败类别。
    contract,  # 取类别名称与规则。
    error_code,  # 识别资源不足。
    read_json,  # 严读上游证据。
    require,  # 用统一条件检查保护输入。
    sha,  # 核对字节身份。
    space,  # 估算中转文件容量。
    table,  # 流式扫过单位索引。
    thresholds,  # 取各列的判定下限。
    verified_assets,  # 先按清单校验再加载。
    write_json,  # 将判定依据写入回执。
)  # 调用者不需要再次声明这些路径。

ARRAYS = (  # 统一写入和校验的成员名。
    "stage1",  # 第一阶段每行只有一个概率。
    "stage2",  # 第二阶段每行留 21 个位置。
    "gate",  # 是否允许进入第二阶段。
    "labels",  # 按类别保存离散结果。
    "internal_status",  # 区分未过门、无命中、命中和失败。
    "external_classified",  # 正式分类的二元指示量。
    "external_unclassified",  # 与分类指示互补，同样可能未知。
)  # 顺序也供后续严格配对使用。


# 用途　按成员规定磁盘结构
# 参数　key 为数组名，n 为计算单位数
# 返回与影响　形状及元素类型
# 上下游　创建临时数组和回读 NPZ 共用
# 例子与预期　shape_type('labels', 2) 得到 (2,21) 及小端 float32。
def shape_type(key, n):  # 按成员规定磁盘结构。
    return (  # 返回同一个成员的两个结构约束。
        (n, 21) if key in ("stage2", "labels") else (n,),  # 标签和第二级为矩阵，其余是向量。
        np.dtype("<U12" if key == "internal_status" else "<f4"),  # 文本需容纳最长的状态，其余用单精度兼容缺值。
    )  # 以固定字节宽度计算映射范围。


# 用途　在调用模型前排除特征行错位
# 参数　folder 为运行目录，n 为预期行数
# 返回与影响　形状 (N,1536) 的映射数组
# 上下游　save_prediction → 只读特征 → 两个阶段
# 例子与预期　D0 传 2 行，若第二行索引仍为 0 就报错。
def validate_features(folder, n):  # 在调用模型前排除特征行错位。
    meta = read_json(folder / F_META)  # 先取编码时留下的结构依据。
    require(  # 特征文件与行索引必须属于同一份回执。
        meta["features_sha256"] == sha(folder / FEATURES)  # 检查实际矩阵内容。
        and meta["index_sha256"] == sha(folder / INDEX),  # 同时防止错配单位表。
        "Feature digest mismatch",  # 不允许只凭同名文件继续。
    )  # 两份摘要必须同时通过。
    values = np.load(folder / FEATURES, mmap_mode="r", allow_pickle=False)  # 按需读页，不反序列化 Python 对象。
    require(  # 实际数组与声明互相核对。
        values.shape == (n, 1536)  # 每个单位占一行且宽度固定。
        and values.dtype == np.float32  # 避免把不同精度特征混用。
        and meta["shape"] == [n, 1536]  # 回执不可虚报行数。
        and meta["dtype"] == "float32",  # 核实对外记录的精度。
        "Feature shape or dtype",  # 提示形状或类型与契约不符。
    )  # 通过结构检查再读数。
    for start in range(0, n, 512):  # 分片限制临时布尔数组大小。
        require(np.isfinite(values[start : start + 512]).all(), "Non-finite input feature")  # 特征中不接受无穷或缺值。
    count = 0  # 第一条索引从零开始。
    for row in table(folder / INDEX, INDEX_FIELDS):  # 逐行读，不将索引整体载入。
        require(  # 每个向量都要能追溯到单位。
            row["feature_index"] == str(count)  # 检查跳号和重复位置。
            and row["unit_id"]  # 不得丢失单位名。
            and int(row["unit_length_bp"]) > 0  # 已进入编码的单位长度必须为正。
            and len(row["unit_sha256"]) == 64,  # 检查十六进制摘要的长度。
            "Invalid feature index",  # 索引格式不满足要求就停止预测。
        )  # 本行通过后再递增。
        count += 1  # 序号只随有效索引推进。
    require(count == n, "Missing feature index rows")  # 保护缺末行和多余行。
    return values  # 下游共享只读视图。


# 用途　从原始两级输出推导五个判定数组
# 参数　first 为一级概率，second 为二级概率，cutoffs 为逐列阈值，failed 为失败掩码
# 返回与影响　含两级原值及判定的七键字典
# 上下游　预测或复查 → decide → 持久化或逐项核对
# 例子与预期　第一阶段 0.75、有效的第二阶段全零且阈值均为 0.5 时得到 Inc_no_call。
def decide(first, second, cutoffs, failed):  # 从原始两级输出推导五个判定数组。
    """A missing value is allowed only at a rejected gate or a documented failure."""  # 缺失必须有门控或错误记录作依据。
    n = len(first)  # 取计划行数作为共同分母。
    require(  # 先核形状以防错误广播。
        first.shape == (n,)  # 每行一个第一阶段概率。
        and second.shape == (n, 21)  # 每行保留固定 21 列。
        and len(cutoffs) == 21  # 每列独立阈值。
        and failed.shape == (n,),  # 失败掩码按单位对齐。
        "Probability shape",  # 避免长度一的掩码错误覆盖整批。
    )  # 检查通过后才组合掩码。
    require((np.isnan(first) | ((first >= 0) & (first <= 1))).all(), "Invalid Stage1 value")  # 概率必须在闭区间内或明确缺失。
    require(np.isfinite(first[~failed]).all(), "Unexplained missing Stage1")  # 第一阶段无值时必须能指向失败记录。
    passed = first >= 0.5  # 恰好等于阈值也能通过。
    valid = passed & ~failed  # 过门后剔除有据可查的失败。
    require(np.isnan(second[~valid]).all(), "Unexpected Stage2 output")  # 未过门或失败不得冒出第二阶段值。
    require(((second[valid] >= 0) & (second[valid] <= 1)).all(), "Invalid or missing Stage2 value")  # 有效的第二阶段不允许任何缺失。
    require((~failed | np.isnan(first) | passed).all(), "Failure with a rejected gate")  # 已正常拒绝的行不能又算失败。
    gate = np.where(np.isnan(first), np.nan, passed).astype("f4")  # 保留未知门控，避免把 NaN 转成否。
    labels = np.zeros((n, 21), dtype="f4")  # 先保留确定的零命中占位。
    labels[valid] = second[valid].astype("f8") >= np.asarray(cutoffs, dtype="f8")  # 升为双精度再按冻结阈值逐列比较。
    classified = labels.any(axis=1).astype("f4")  # 任一正式命中即有分类。
    status = np.where(  # 同时保留内部分支区别。
        passed, np.where(classified, "Inc_called", "Inc_no_call"), "Unclassified"  # 同样没有正式标签，也要区分过门与否。
    ).astype("U12")  # 固定状态列字符容量。
    status[failed] = "failed"  # 有失败依据时优先标识失败。
    labels[failed] = classified[failed] = np.nan  # 失败行的标签及分类均未知。
    return dict(  # 把原值和派生量一起返回。
        zip(ARRAYS, (first, second, gate, labels, status, classified, 1 - classified), strict=True)  # 未分类指示取补数，未知仍为空值。
    )  # 键数必须严格相等。


class UnitPredictionError(ValueError):  # 标识适配器已定位的单个单位异常。
    """A model adapter may report a specifically attributable unit-local failure."""  # 不将共享环境故障错误归到某行。


class _BatchError(Exception):  # 先保留尚未能定位的数值问题。
    """An unclassified numerical exception still needs a successful control."""  # 需要后续拆分和成功对照才可隔离。


# 用途　兼容两种输出容器并提取正类列
# 参数　model 为计算对象，block 为当前特征块，stage 为当前阶段
# 返回与影响　一维或二维 float32 数组
# 上下游　_predict → 模型公开接口 → 按列还原
# 例子与预期　单输出的两列为 [0.8,0.2] 时得到正类约 0.2。
def _positive(model, block, stage):  # 兼容两种输出容器并提取正类列。
    try:  # 把可拆批的数值问题与资源问题分开。
        result = model.predict_proba(block)  # 模型只接收当前块的特征。
    except (FloatingPointError, ValueError) as exc:  # 只处理预期的两类计算异常。
        if error_code(exc) == 31:  # 资源耗尽无法用个别失败解释。
            raise Error(31, str(exc)) from exc  # 保留资源退出类别及原始原因。
        raise _BatchError(str(exc)) from exc  # 保留因果链供拆批判断。
    if stage == 1:  # 单输出模型按两个类别给概率。
        require(  # 验证正类列位置确实可用。
            list(model.classes_) == [0, 1]  # 确保第二列对应标签 1。
            and isinstance(result, np.ndarray)  # 第一阶段要求一个矩阵。
            and result.shape == (len(block), 2),  # 一行输入对应两个类别值。
            "Stage1 model interface",  # 提示当前模型接口不匹配。
            30,  # 共享模型异常按计算错误退出。
        )  # 形状确定后才取列。
        return result[:, 1].astype("f4")  # 保留正类并统一概率精度。
    require(isinstance(result, list) and len(result) == 21, "Stage2 interface", 30)  # 第二阶段每类一个概率矩阵。
    cols = []  # 准备逐列装配多输出。
    for labels, values in zip(model.classes_, result, strict=True):  # 每个概率列集跟随本类实际类别顺序。
        require(  # 同时检查类别集合及批量行数。
            set(labels).issubset({0, 1}) and values.shape == (len(block), len(labels)),  # 允许某标签训练时只有一类。
            "Stage2 class structure",  # 列结构异常意味着不能解释模型输出。
            30,  # 不能降级成单条未分类。
        )  # 只有通过校验的列可参与拼装。
        cols.append(values[:, list(labels).index(1)] if 1 in labels else np.zeros(len(block)))  # 没有正类列时该输出已知为零。
    return np.column_stack(cols).astype("f4")  # 按固定类别次序得到 B×21。


# 用途　按全局 feature_index 写回概率，并把单个单位的计算异常登记在同一特征行。
# 参数　model 为当前阶段模型，features 为完整特征矩阵。ids 保存本批各单位从 0 起的全局 feature_index，分块和门控筛选后仍沿用它。row_index 表示输入位置，块内序号只用于遍历。dest 是完整阶段概率数组，stage 是阶段号，failures 按全局特征行登记失败。
# 返回与影响　无返回值。有效概率写到 dest[ix]，失败信息记到 failures[ix]，其他行保持原值。
# 上下游　_run_stage 生成 ids，_positive 返回当前块的概率。用 feature_index.tsv 中的 unit_id 连接 record_map.tsv，才能找回原始记录的 row_index。
# 例子与预期　若第二阶段筛出 ids=[0, 2]，块内位置 1（第二个结果）写回 dest[2]。若该单位失败则登记 failures[2]，保留 dest[0] 的成功值，dest[1] 不动。
def _predict(model, features, ids, dest, stage, failures):  # 按完整矩阵中的全局 feature_index 写回概率或登记失败。
    try:  # 先尝试一次处理整个小块。
        values = _positive(model, features[ids], stage)  # 按 ids 取出本批特征。返回数组的第 k 个位置对应全局特征行 ids[k]。
    except _BatchError as exc:  # 对可疑批次进一步定位。
        if len(ids) > 1:  # 多行异常暂不能归因。
            for ix in ids:  # ix 仍是该单位在完整特征矩阵中的行号。
                _predict(model, features, np.array([ix]), dest, stage, failures)  # 只把批量缩为 1，重试时保留原全局 feature_index。
            return  # 子调用已处理本块，避免重复写。
        failures[int(ids[0])] = {  # 以失败单位的全局 feature_index 为键，便于和概率数组核对。
            "stage": stage,  # 保留出错的阶段。
            "cause": str(exc)[:240] or type(exc.__cause__).__name__,  # 限制错误文本长度并保留类型后备信息。
            "evidence": "unit_error"  # 区分明确的单行证据。
            if isinstance(exc.__cause__, UnitPredictionError)  # 检查模型适配器原始异常类型。
            else "isolated_exception",  # 其余异常仍需成功对照。
        }  # 留下可供回执核对的原因。
        return  # 保持原先的未知占位。
    for ix, value in zip(ids, values, strict=True):  # 按相同顺序把块内返回值与全局特征行配对。
        if np.isfinite(value).all() and np.min(value) >= 0 and np.max(value) <= 1:  # 任一分量越界都会使整行不可信。
            dest[ix] = value  # ix 是全局 feature_index，只改本单位对应的概率位置。
        else:  # 有实际返回但数值不合规。
            failures[int(ix)] = {  # 即使门控后只剩一个单位，仍按全局特征行登记。
                "stage": stage,  # 指出哪一级给出异常值。
                "cause": "invalid_probability",  # 避免裁剪后伪装成概率。
                "evidence": "invalid_row",  # 这类证据与共享异常有别。
            }  # 原位缺值保持不动。


# 用途　仅对本阶段需要的行做分块推理
# 参数　files 为资产路径表，arrays 为数组组，features 为特征矩阵，cfg 为生效配置，failures 为失败依据，monitor 为进度对象，stage 为当前阶段，count 为实际数量，lengths 为单位长度
# 返回与影响　更新磁盘数组并报告进度
# 上下游　save_prediction → _predict → 分阶段完成检查
# 例子与预期　第一阶段 3 行只有 1 行过门时，第二阶段分母为 1。
def _run_stage(files, arrays, features, cfg, failures, monitor, stage, count, lengths=None):  # 仅对本阶段需要的行做分块推理。
    monitor.begin(f"predict.stage{stage}", count, "batch=0")  # 两个阶段分母不同，重新开始计时。
    if not count:  # 没有过门时无需打开第二模型。
        return  # 保留第二阶段的缺值占位。
    import joblib  # 只在有实际工作时引入模型读取库。

    model = joblib.load(files[f"stage{stage}.joblib"], mmap_mode="r")  # 仅加载已核准制品，尽量使用只读映射。
    require(  # 确认模型符合冻结结构。
        model.n_features_in_ == 1536  # 每棵树应接收同宽输入。
        and len(model.estimators_) == 500  # 树数也是版本检查的一部分。
        and model.n_outputs_ == (1 if stage == 1 else 21),  # 两个阶段分别输出一项和 21 项。
        "Unexpected frozen RF structure",  # 提示模型与输入约定不合。
        11,  # 按资产不匹配报告。
    )  # 检查后才能设置运行参数。
    model.n_jobs = 1  # 限制模型内部并行，避免资源争用。
    done = bases = 0  # 分别累计完成量与实际碱基数。
    for start in range(0, len(features), cfg["rf_block"]):  # 按本次生效的块大小遍历。
        ids = np.arange(start, min(start + cfg["rf_block"], len(features)))  # 从 start 起生成全局 feature_index，区间上界不计入，最多取到 N−1。
        sizes = [next(lengths) for _ in ids] if lengths is not None else []  # 先按原序消费长度，再筛第二阶段。
        if stage == 2:  # 本级只评估候选。
            ids = ids[arrays["stage1"][ids] >= 0.5]  # 按一级门控筛选，留下的 ids 仍是全局 feature_index，不从 0 重新编号。
        if len(ids):  # 跳过本块零候选的情况。
            _predict(model, features, ids, arrays[f"stage{stage}"], stage, failures)  # 用相同的全局特征行访问完整矩阵和本阶段概率数组。
            done += len(ids)  # 只加上本阶段实际尝试的行数。
            if sizes:  # 若提供了长度则统计吞吐。
                bases += sum(sizes[i - start] for i in ids)  # 只有查本块的长度列表才减 start，写回概率仍用全局位置。
            monitor.tick(done, f"batch={len(ids)}", bases)  # 上报实际批量，尾块可能更小。
    monitor.emit()  # 补发本阶段最后一次进度。
    require(done == count, "Stage count")  # 防止漏掉计划中的单位。
    stage_bad = [f for f in failures.values() if f["stage"] == stage]  # 按阶段汇集失败证据。
    if len(stage_bad) == count and any(f["evidence"] == "isolated_exception" for f in stage_bad):  # 全阶段异常又无对照时不可全当局部错误。
        raise Error(30, "No successful control for model exception")  # 共享问题阻止交付。
    # Count all planned positions, including successful Stage1 rejections.
    require(len(failures) < len(features), "All planned units failed", 30)  # 第一阶段已正常拒绝也算有效结论。
    del model  # 先释放引用再去下一阶段。
    gc.collect()  # 减少两份大模型同时驻留的机会。


# 用途　按包内偏移量映射数组
# 参数　path 指向已存在且可读的 probabilities.npz，内含七个未压缩的 NPY 成员。n 是全局特征行数，按它检查形状、类型与字节布局，再只读映射各数组。
# 返回与影响　七个只读数组的字典
# 上下游　check_prediction → 解读成员头 → 核对
# 例子与预期　N=2 时 stage2 应为 (2,21)，替换成压缩成员会拒绝。
def load_arrays(path, n):  # 按包内偏移量映射数组。
    """Read our uncompressed NPY members in place, without unpacking N rows to RAM."""  # 数组直接映射到容器内部字节。
    arrays = {}  # 按成员名保存视图。
    with zipfile.ZipFile(path) as archive, path.open("rb") as raw:  # 分别读取目录和原始偏移。
        require(sorted(archive.namelist()) == sorted(k + ".npy" for k in ARRAYS), "NPZ members")  # 拒绝少项、多项和重名。
        for key in ARRAYS:  # 沿用固定的七成员顺序。
            info = archive.getinfo(key + ".npy")  # 从中央目录得到本地头偏移。
            require(info.compress_type == zipfile.ZIP_STORED, "Unexpected compression")  # 压缩成员无法直接按字节定位数组。
            raw.seek(info.header_offset)  # 移动到当前成员头。
            header = raw.read(30)  # 先读固定长度结构。
            require(header.startswith(b"PK\x03\x04"), "Invalid ZIP header")  # 校验 ZIP 本地头标记。
            raw.seek(sum(struct.unpack("<HH", header[26:])), 1)  # 再跳过文件名和扩展字段。
            start = raw.tell()  # 记录 NPY 成员起点。
            require(np.lib.format.read_magic(raw) == (1, 0), "Unsupported NPY")  # 按约定版本解读后续格式。
            shape, fortran, dtype = np.lib.format.read_array_header_1_0(raw)  # 取得维度、存储顺序及类型。
            require(  # 独立验证字节范围。
                (shape, dtype) == shape_type(key, n)  # 行数与类型均须匹配。
                and not fortran  # 要求按行连续的布局。
                and raw.tell() - start + int(np.prod(shape)) * dtype.itemsize == info.file_size,  # 头大小加元素数乘元素宽度应正好占满成员。
                "Array shape or type: " + key,  # 指出具体损坏的数组。
            )  # 确保未偏移到另一个成员。
            arrays[key] = np.memmap(path, mode="r", offset=raw.tell(), shape=shape, dtype=dtype)  # 从数据区起点建立只读视图。
    return arrays  # 保留容器映射交给核验。


# 用途　从概率独立重建离散判定
# 参数　folder 为运行目录，n 为计算单位数
# 返回与影响　七个已核过的只读数组
# 上下游　核验或汇总 → decide → 核对已有五个判定数组
# 例子与预期　把某个有效门控翻转后即使更新文件摘要，也会在重建时发现不一致。
def check_prediction(folder, n):  # 从概率独立重建离散判定。
    meta = read_json(folder / P_META)  # 先确认预测回执。
    require(  # 绑定概率实物及判定规则。
        meta["probabilities_sha256"] == sha(folder / PROBS)  # 比对整个概率包。
        and meta["row_count"] == n  # 核实样本数。
        and meta["labels"] == contract()["predict"]["labels"]  # 阻止固定标签顺序漂移。
        and meta["thresholds"] == thresholds()  # 阈值表与本版一致。
        and meta["threshold_stage1"] == 0.5,  # 一级决策边界也必须一致。
        "Prediction receipt",  # 定位回执与固定规则冲突。
    )  # 再做内容层复查。
    arrays = load_arrays(folder / PROBS, n)  # 从磁盘读取七数组视图。
    failures = {v["feature_index"]: v for v in meta["failures"]}  # 将错误清单转成按位置查询的字典。
    require(len(failures) == len(meta["failures"]) < n, "Failure count")  # 重复位置会缩短字典，全部失败也不能交付。
    for pos, detail in failures.items():  # 逐一复核有证据的行。
        require(  # 确认失败说明内部一致。
            0 <= pos < n  # 定位不得超出特征行。
            and detail["cause"]  # 缺少出错原因不能证明失败。
            and detail["stage"] in (1, 2)  # 失败只能来自两级之一。
            and bool(np.isnan(arrays["stage1"][pos])) == (detail["stage"] == 1),  # 第二级失败须保留第一级已有概率。
            "Invalid failure evidence",  # 指出失败依据缺陷。
        )  # 防止用缺值推测失败。
    for i, row in enumerate(table(folder / INDEX, INDEX_FIELDS)):  # 顺读特征索引确认失败归属。
        if i in failures:  # 仅查询清单中的失败行。
            require(row["unit_id"] == failures[i]["unit_id"], "Failure position")  # 行号正确且单位名一致才可信。
    for i in range(0, n, 1024):  # 限制判定回放的临时内存。
        sl = slice(i, min(n, i + 1024))  # 尾片可能不足一整块。
        mask = np.array([j in failures for j in range(i, sl.stop)])  # 用全局行号生成块内掩码。
        expected = decide(arrays["stage1"][sl], arrays["stage2"][sl], meta["thresholds"], mask)  # 仅从原始概率和依据重算判定。
        for key in ARRAYS[2:]:  # 逐个比对五项派生结果。
            require(  # 比较时按数据类型处理未知。
                np.array_equal(expected[key], arrays[key][sl], equal_nan=key != "internal_status"),  # 数值缺值必须同位，文本必须相同。
                f"Prediction mismatch: {key}",  # 报出出错的具体成员。
            )  # 发现任一不一致停止。
    return arrays  # 通过后直接复用映射。


# 用途　组织两阶段计算和成组输出
# 参数　folder 为运行目录，out 为暂存目录，n 为计算单位数，cfg 为生效配置，context 为计算依据，monitor 为进度对象
# 返回与影响　在暂存区落下概率包与回执
# 上下游　advance → 特征与资产预检 → 两级预测 → 提交前检查
# 例子与预期　输入 D0 的两行特征，两个成员 stage1 和 labels 分别有 2 和 2×21 个位置。
def save_prediction(folder, out, n, cfg, context, monitor):  # 组织两阶段计算和成组输出。
    monitor.begin("predict", n, "checking features and RF")  # 将特征预检耗时纳入进度。
    features = validate_features(folder, n)  # 先验证特征而非直接加载权重。
    files = verified_assets(cfg, "predict")  # 核验两模型和阈值来源。
    cuts = thresholds()  # 读固定顺序的 21 个阈值。
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)  # 查询当前软上限与系统硬上限。
    if 0 < soft < 32768:  # 只在可调整且偏低时处理。
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(32768, hard) if hard > 0 else 32768, hard))  # 不超过当前进程获准的硬上限。
    space(out, n * 600 + 65536)  # 预留临时矩阵和最终文件空间。
    (out / PROBS).parent.mkdir(parents=True, exist_ok=True)  # 在暂存目录建立预测子目录。
    failures = {}  # 按特征行收集异常。
    with TemporaryDirectory(dir=out) as tmp:  # 确保临时映射只活在本阶段。
        arrays = {}  # 建立工作区的七个数组。
        for key in ARRAYS:  # 逐个分配，避免一次占满内存。
            shape, dtype = shape_type(key, n)  # 按固定数据类型规划字节。
            arrays[key] = np.memmap(tmp + "/" + key, dtype=dtype, mode="w+", shape=shape)  # 将工作数组放到临时文件。
        arrays["stage1"].fill(np.nan)  # 未成功计算前一级概率未知。
        arrays["stage2"].fill(np.nan)  # 未过门时二级保留未知。
        try:  # 区分预期错误和模型层异常。

            # 用途　为每个阶段单独建立长度流
            # 参数　无外部参数
            # 返回与影响　按特征行序给出整数长度
            # 上下游　save_prediction → _run_stage → 进度统计
            # 例子与预期　用正式 D0 两行，先后取出 889 和 901。
            def lengths():  # 为每个阶段单独建立长度流。
                return (int(row["unit_length_bp"]) for row in table(folder / INDEX, INDEX_FIELDS))  # 按索引流提供本阶段统计用长度。

            _run_stage(files, arrays, features, cfg, failures, monitor, 1, n, lengths())  # 一级分母为全部 N 行。
            passed = sum(  # 计算第二级确切分母。
                int(np.count_nonzero(arrays["stage1"][j : j + 4096] >= 0.5))  # 按块统计过门行数。
                for j in range(0, n, 4096)  # 限制计数的即时内存。
            )  # 块计数相加得到全部候选。
            _run_stage(files, arrays, features, cfg, failures, monitor, 2, passed, lengths())  # 重新从索引首行读长度。
        except (Error, MemoryError, OSError):  # 已有明确原因则保持原分类。
            raise  # 交由外层入口决定退出码。
        except Exception as exc:  # 其他错误不能冒充局部失败。
            raise Error(31 if error_code(exc) == 31 else 30, str(exc)) from exc  # 区分资源不足与共享模型错误。
        for i in range(0, n, cfg["rf_block"]):  # 最后按块形成离散结果。
            sl = slice(i, min(n, i + cfg["rf_block"]))  # 保持尾块有效范围。
            mask = np.array([j in failures for j in range(i, sl.stop)])  # 失败位置仍相对全局索引。
            rows = decide(arrays["stage1"][sl], arrays["stage2"][sl], cuts, mask)  # 使用与核验完全一致的判定函数。
            for key in ARRAYS[2:]:  # 原始两级概率无需改写。
                arrays[key][sl] = rows[key]  # 将派生向量写入对应切片。
        np.savez(out / PROBS, **arrays)  # 选择不压缩的 NPZ，支持按偏移读取。
        # WSL DrvFS cannot remove the directory while its mapped files remain open.
        del rows, arrays  # 关闭临时映射后再离开目录。
        gc.collect()  # 避免跨文件系统残留打开句柄。
    details = [  # 准备可追溯的个别失败明细。
        dict(feature_index=i, unit_id=row["unit_id"], **failures[i])  # 为失败位置补上稳定的单位名。
        for i, row in enumerate(table(folder / INDEX, INDEX_FIELDS))  # 保持特征行的原顺序。
        if i in failures  # 正常行不重复记录。
    ]  # 没有失败时这里是空列表。
    meta = dict(  # 构建阶段回执。
        context,  # 继承本次运行身份和规则。
        row_count=n,  # 保存数组行数。
        gate_count=passed,  # 另记实际进入二级的行数。
        failures=details,  # 记录定位信息而非仅给总数。
        threshold_stage1=0.5,  # 固定第一级比较阈值。
        thresholds=cuts,  # 保留逐标签判断依据。
        labels=contract()["predict"]["labels"],  # 固定列序才能解释矩阵。
        features_receipt_sha256=sha(folder / F_META),  # 向上绑定特征回执。
        probabilities_sha256=sha(out / PROBS),  # 向下绑定最终的七数组。
        metrics=monitor.metrics(),  # 保留实际阶段资源与耗时。
    )  # 回执与概率包准备成组提交。
    write_json(out / P_META, meta)  # 在同一暂存区写回执。
