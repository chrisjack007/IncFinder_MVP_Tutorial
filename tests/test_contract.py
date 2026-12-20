"""Public, deterministic contract tests. None of the fixtures requires model weights."""  # 这些断言用可公开的确定性数据，不加载真实权重。

import csv  # 用标准库直接核对映射和表格。
import gzip  # 构造压缩输入及尾部损坏。
import json  # 检查逻辑值与序列化之间的转换。
import shutil  # 只修改隔离的配置副本。
from pathlib import Path  # 使样例不依赖命令启动位置。

import common as c  # 共用字段、错误和摘要定义。
import encode_ntv3 as nt  # 测试批次与乱序回填。
import mode_control as mc  # 测试切分和汇总。
import numpy as np  # 以手工矩阵给出明确预期。
import predict_rf as rf  # 使用正式判定函数。
import pytest  # 生成多种边界用例。
import read_sequences as reader  # 从实际读取层构造记录。
import write_csv as out  # 检查主表格式与回读。

ROOT = Path(__file__).resolve().parents[1]  # 限定为当前工程的样本。


# 用途　识别不能继续的文件结构错误
# 参数　tmp_path 为用例临时目录，raw 为输入样本，reason 为预期主因
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 识别不能继续的文件结构错误 → 断言定位差异
# 例子与预期　用 -k test_damaged_input 选例，质量总长不符得到指定原因和退出码 10。
@pytest.mark.parametrize(  # 一个文件级反例生成一次测试。
    "raw,reason",  # 按原始字节和失败原因配对。
    [  # 覆盖空文件、结构及压缩错误。
        (b"", "empty_file"),  # 空文件没有可识别的记录。
        (b"ACT\n", "missing_initial_header"),  # 序列前缺少起始标志。
        (b"@x\nA\n", "missing_plus"),  # 质量分隔行缺失。
        (b"@x\nA\n@b\n", "missing_plus"),  # 下一标题提前出现仍无法确定结束。
        (b"@x\nAAA\n+\n!!\n", "quality_length_mismatch"),  # 质量少一个位置。
        (b"@x\nAAA\n+\n!!!!", "quality_length_mismatch"),  # 质量多一个位置。
        (b"@x\nAAA\n+\n!!!\ntail\n", "quality_length_mismatch"),  # 末尾残留破坏下一记录边界。
        (gzip.compress(b">r\nACGT\n")[:-6], "gzip_corrupt"),  # 裁去压缩流尾部以触发完整性错误。
    ],  # 以上均不得部分成功。
)  # 逐场景注入参数。
def test_damaged_input(tmp_path, raw, reason):  # 识别不能继续的文件结构错误。
    f = tmp_path / "input"  # 去掉扩展名以检验内容识别。
    f.write_bytes(raw)  # 保留无效字节和换行。
    with pytest.raises(c.Error, match=reason) as err:  # 同时匹配异常类别及具体原因。
        list(reader.iter_records(f))  # 耗尽流才会发现文件末尾错误。
    assert err.value.code == 10  # 统一返回文件输入错误。


# 用途　核换行与压缩形式
# 参数　tmp_path 为用例临时目录，zipped 为是否压缩，fmt 为输入格式
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核换行与压缩形式 → 断言定位差异
# 例子与预期　用 -k test_q0_wrapped 选例，四种组合均还原两条相同序列，文件摘要跟随输入字节。
@pytest.mark.parametrize("zipped", [True, False])  # 分别测压缩和原始输入。
@pytest.mark.parametrize("fmt", ["fastq", "fasta"])  # 与两种文件格式交叉，得到四项。
def test_q0_wrapped(tmp_path, zipped, fmt):  # 核换行与压缩形式。
    raw = (ROOT / "examples" / ("Q0." + fmt)).read_bytes()  # 读取多行原始样例。
    f = tmp_path / "raw"  # 使用相同无后缀名。
    f.write_bytes(gzip.compress(raw) if zipped else raw)  # 仅改变外层容器。
    info = {}  # 接收读完后的文件摘要。
    records = list(reader.iter_records(f, info))  # 小夹具一次展开便于逐项检查。
    assert info["sha256"] == c.sha(f) and info["gzip"] is zipped  # 字节身份跟随压缩文件，解码结果另查。
    assert len(records) == 2 and records[0].header == "q one"  # 确认条数和标题原文。
    assert [r.record_id for r in records] == ["q", "q"]  # 同名记录必须各自保留。
    assert [r.sequence for r in records] == [  # 对照统一的序列内容。
        r.sequence for r in reader.iter_records(ROOT / "examples/Q0.fasta")  # 以未压缩版本作为字符参考。
    ]  # 检查跨行拼接和顺序。


# 用途　核对重复记录和单一原因
# 参数　tmp_path 为用例临时目录
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核对重复记录和单一原因 → 断言定位差异
# 例子与预期　用 -k test_input_independence_and_reason 选例，四条记录独立编号，缺标题的有效序列仍进入计划。
def test_input_independence_and_reason(tmp_path):  # 核对重复记录和单一原因。
    f = tmp_path / "records"  # 构建独立文本输入。
    f.write_text(  # 把四种重复关系和异常揉在同一文件。
        ">a  test\t2\n"  # 标题含连续空格和制表符。
        + "a" * 200  # 首条使用小写。
        + "\n>a\n"  # 重复同一个 ID。
        + "A" * 200  # 内容仅大小写不同。
        + "\n>b\n"  # 改成新 ID。
        + "a" * 200  # 保持相同内容。
        + "\n>b\n"  # 再次复用第二个 ID。
        + "g" * 200  # 这一次改变序列。
        + "\n>\n>\nn\n>\n-\n>\n"  # 依次安排空、全 N、非法和缺标题。
        + "acgt" * 60  # 缺标题但长度合法。
        + "\n>NA\nNAC\n"  # 原文 NA 不等于缺失。
    )  # 输入中包含多种主因竞争。
    records = reader.iter_records(f)  # 只获得惰性迭代器。
    assert iter(records) is records  # 检查未预先转成列表。
    rows = [next(mc.plan_rows(r, "direct"))[0] for r in records]  # 每条整记录产生一个计划位置。
    assert rows[0][2] == "a  test\t2"  # 标题内部空白不能压缩。
    assert rows[0][4] == rows[1][4] == rows[2][4] == c.digest(b"A" * 200)  # 前三条规范化后摘要相同。
    assert len({r[5] for r in rows[:4]}) == 4 and rows[3][4] != rows[2][4]  # 每个位置仍有独立单位名。
    assert [r[-1] for r in rows[4:]] == [  # 按原序核后五种主因。
        "empty_sequence",  # 空长度优先。
        "all_n_sequence",  # 全 N 优先于过短。
        "invalid_character",  # 非法字符优先于过短。
        "missing_header",  # 缺少标题只提示。
        "below_minimum_length",  # 有合法字符仍可能太短。
    ]  # 确认异常顺序。
    assert rows[4][3] == 0 and rows[7][-2] == "ready" and rows[8][1] == "NA"  # 空记录长度为零且合法无标题仍计算。


# 用途　核对片段闭区间
# 参数　size 为记录长度，lengths 为预期片段长度
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核对片段闭区间 → 断言定位差异
# 例子与预期　用 -k test_partition 选例，长度 10199 得到 5000、5199 两段，末位为 10199。
@pytest.mark.parametrize(  # 通过不同全长验证切分边界。
    "size,lengths",  # 预期长度直接手写。
    [  # 从最短可计算长度到三段。
        (200, [200]),  # 刚达到下限。
        (10000, [10000]),  # 刚达到单段上限。
        (10001, [5000, 5001]),  # 直接切会留下一个碱基。
        (10199, [5000, 5199]),  # 重分配短尾的最后一个长度。
        (10200, [10000, 200]),  # 尾段正好 200，可保留。
        (20000, [10000, 10000]),  # 整倍数不多出空片段。
        (20001, [10000, 5000, 5001]),  # 前段不变，只调整最后一对。
    ],  # 用例组到此为止。
)  # 对应相同的坐标断言。
def test_partition(size, lengths):  # 核对片段闭区间。
    parts = list(mc.segments(size))  # 展开闭区间便于检查。
    assert [b - a + 1 for a, b in parts] == lengths  # 长度计算须把首尾都计入。
    assert parts[0][0] == 1 and parts[-1][1] == size  # 首尾相连到原序列两端。


# 用途　乱序编码结果按位置回填
# 参数　无外部参数
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 乱序编码结果按位置回填 → 断言定位差异
# 例子与预期　用 -k test_reordered_windows 选例，先算 0、3、4 再算 1、2，最终恢复 0 至 4。
def test_reordered_windows():  # 乱序编码结果按位置回填。
    window = [  # 构造长短交错的小窗口。
        (i, str(i), "A" * k, c.digest(b"A" * k))  # 每条保留位置、名字、文本和摘要。
        for i, k in enumerate((200, 10000, 10000, 200, 200))  # 故意让相等长度出现在不同位置。
    ]  # 长度排序会打破输入原序。
    batches = list(nt.iter_batches(sorted(window, key=lambda x: len(x[2])), 4, 10112))  # 按长度组织批次并设批量限制。
    assert [[r[0] for r in b] for b in batches] == [[0, 3, 4], [1], [2]]  # 先处理相同的短行，再算长行。
    print("scattered 0,3,4 then 1,2")  # 留下一条便于课堂观察的轨迹。
    result = [(b, np.array([[unit[0]] * 1536 for unit in b], dtype="f4")) for b in batches]  # 把模拟单位的全局 feature_index 填满 1536 维，便于检查乱序回填。
    dest = np.zeros((5, 1536), "f4")  # 预留原顺序的 5 行。
    import hashlib  # 同时模拟增量摘要。
    import io  # 把索引写进内存文本。

    text = io.StringIO()  # 避免为五条模拟数据创建磁盘表。

    # 用途　重用同一批次回填入口
    # 参数　batch 为同批单位
    # 返回与影响　就地更新索引和矩阵
    # 上下游　乱序与异常批 → scatter_window → 矩阵核对
    # 例子与预期　传入缺少第二批的列表应拒绝。
    def apply(batch):  # 重用同一批次回填入口。
        nt.scatter_window(window, batch, dest, csv.writer(text), 0, hashlib.sha256())  # 把待测组合送进真实回填逻辑。

    apply(result)  # 先看正确的乱序批。
    assert list(dest[:, 0]) == list(range(5))  # 回填后第一列应依次为全局 feature_index 0 到 4。
    assert [int(s[0]) for s in text.getvalue().splitlines()] == list(range(5))  # 索引行序必须同时恢复。
    for bad in (  # 三个反例分别破坏完整性。
        result[:1],  # 少一批。
        result + result[:1],  # 重复第一批。
        [(window, np.full((5, 1536), np.nan, dtype="f4"))],  # 形状正确但全为未知。
    ):  # 对每种破坏单独断言。
        with pytest.raises(c.Error):  # 不允许发布残缺结果。
            apply(bad)  # 用同一入口避免测偏。
    assert all(len(b) == 1 for b in nt.iter_batches(window, 8, 10112, lambda: 1))  # 可用资源很少时缩小到单条。


# 用途　核对资产和标签漂移
# 参数　tmp_path 为用例临时目录，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核对资产和标签漂移 → 断言定位差异
# 例子与预期　用 -k test_asset_guard 选例，对测试副本交换前两类后读取契约会失败。
def test_asset_guard(tmp_path, monkeypatch):  # 核对资产和标签漂移。
    assert len(c.asset_rows()) == 14  # 清单应恰好覆盖 14 个条目。
    with pytest.raises(c.Error) as setup:  # 先测编码资产不可用。
        nt.verify_encoder({"nt_dir": str(tmp_path), "vendor_dir": str(tmp_path)})  # 仅提供空临时路径。
    assert setup.value.code == 11  # 按设置错误处理。
    with pytest.raises(c.Error):  # 森林也要独立检查。
        c.verified_assets({"rf_dir": str(tmp_path)}, "predict")  # 没有权重不能继续预测。
    shutil.copytree(c.CFG, tmp_path / "config")  # 复制小配置，不动原始文件。
    monkeypatch.setattr(c, "CFG", tmp_path / "config")  # 只改当前测试查找位置。
    p = c.CFG / "thresholds.tsv"  # 锁定副本的阈值表。
    p.write_bytes(p.read_bytes()[:-1] + b"!")  # 修改一个字节，大小不变。
    with pytest.raises(c.Error):  # 摘要检测须发现变化。
        c.thresholds()  # 直接触发阈值核验。
    cfg = c.contract()  # 单独读取未改动的结构定义。
    cols = cfg["predict"]["labels"]  # 选取预测端标签列。
    cols[1], cols[0] = cols[0], cols[1]  # 交换位置但保持集合不变。
    (c.CFG / "contract.json").write_text(json.dumps(cfg))  # 只写回测试配置。
    with pytest.raises(c.Error):  # 次序不同也不能接受。
        c.contract()  # 核写表列与标签次序的一致性。
    (c.CFG / "assets.json").write_bytes(b"{}")  # 最终破坏资产目录本身。
    with pytest.raises(c.Error):  # 空对象不应被接受。
        c.asset_rows()  # 先检查清单的固定摘要。


# 用途　用手工指定的概率构造可控分支
# 参数　passes 为一级结果，positive 为命中位置，failures 为失败依据
# 返回与影响　七个受控数组
# 上下游　判定及汇总测试 → decide → 断言
# 例子与预期　observations([0.25]) 的 gate 为 0，二级全缺失。
def observations(passes, positive=(), failures=()):  # 用手工指定的概率构造可控分支。
    size = len(passes)  # 确定模拟行数。
    first = np.array(passes, dtype="f4")  # 统一成正式概率精度。
    second = np.zeros((size, 21), dtype="f4")  # 默认手工设置有效二级全零。
    second[first < 0.5] = np.nan  # 未过门应全为缺失值。
    for idx, k in positive:  # 按行列位置指定需要的命中。
        second[idx, k] = 1  # 注入明确的阳性分数。
    mask = np.zeros(size, bool)  # 先假定每一行都可评价。
    mask[list(failures)] = True  # 标出指定故障位置。
    second[mask] = np.nan  # 失败行不伪造二级概率。
    return rf.decide(first, second, c.thresholds(), mask)  # 交给真实规则判定，模拟仅替代模型输出。


# 用途　分开门控、无命中和失败
# 参数　无外部参数
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 分开门控、无命中和失败 → 断言定位差异
# 例子与预期　用 -k test_decisions_and_missing 选例，第一阶段恰为 0.5 且二级有效全零时状态为 Inc_no_call。
def test_decisions_and_missing():  # 分开门控、无命中和失败。
    a = observations([0.25, 0.5, 0.75, np.nan, 0.875], [(4, 0)], (2, 3))  # 五行分别覆盖拒绝、无命中、两类失败和命中。
    assert a["internal_status"].tolist() == [  # 检查内部文字状态及原序。
        "Unclassified",  # 未过门。
        "Inc_no_call",  # 过门且已评估但无命中。
        "failed",  # 保留一级概率的二级失败。
        "failed",  # 一级已经失败。
        "Inc_called",  # 有正式命中。
    ]  # 结束预期状态清单。
    assert a["gate"][:3].tolist() == [0, 1, 1] and np.isnan(a["gate"][3])  # 二级失败仍保留门控，一级失败则未知。
    assert np.isnan(a["labels"][2:4]).all() and not a["labels"][:2].any()  # 失败标签未知，正常无命中是已知零。
    assert list(a) == list(rf.ARRAYS)  # 成员顺序符合固定约定。
    for k, arr in a.items():  # 逐项检查而非只看表格。
        assert (arr.shape, arr.dtype) == rf.shape_type(k, 5)  # 检查形状与数据类型。
    for bad in (np.inf, -1, 2, np.nan):  # 加入越界、非有限与无依据缺失。
        with pytest.raises(c.Error):  # 一级概率检查应报错。
            observations([bad])  # 对每个反例只传一条。
    second = np.full((1, 21), np.nan)  # 构造全缺失二级。
    with pytest.raises(c.Error):  # 已过门但无故缺二级必须拒绝。
        rf.decide(np.array([0.6]), second, c.thresholds(), np.zeros(1, bool))  # 不允许把这种情况当无命中。
    with pytest.raises(c.Error):  # 反向异常也要识别。
        rf.decide(np.array([0.4]), np.zeros_like(second), c.thresholds(), np.zeros(1, bool))  # 未过门不得有实际二级输出。


# 用途　区分局部和共享异常
# 参数　无外部参数
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 区分局部和共享异常 → 断言定位差异
# 例子与预期　用 -k test_local_and_shared_model_errors 选例，中间行异常时能保住两侧，运行错误仍抛出。
def test_local_and_shared_model_errors():  # 区分局部和共享异常。
    class Local:  # 仅模拟与特定输入关联的异常。
        classes_ = [0, 1]  # 类别位置符合单输出接口。

        # 用途　模拟只在特定行触发的数值问题
        # 参数　self 为当前实例，x 为小批输入
        # 返回与影响　两列概率或 ValueError
        # 上下游　局部替身 → 拆批 → 单位失败证据
        # 例子与预期　带标记 1 的输入失败，其余返回正类 0.25。
        def predict_proba(self, x):  # 模拟只在特定行触发的数值问题。
            if 1 in x:  # 观察是否包含哨兵位置。
                raise ValueError("isolated")  # 触发拆批以定位该行。
            return np.repeat([[0.75, 0.25]], len(x), axis=0)  # 其他行给出稳定的两列概率。

    matrix = np.arange(3)[:, None]  # 三条位置值作为模拟特征。
    dest = np.full(3, np.nan)  # 尚未完成的结果用缺值保留。
    bad = {}  # 收集可定位失败。
    rf._predict(Local(), matrix, np.arange(3), dest, 1, bad)  # 先整批尝试再拆出失败位置。
    assert bad[1]["stage"] == 1 and np.isnan(dest[1]) and dest[0] == dest[2] == 0.25  # 失败居中也不能挤掉其余行。

    class Global(Local):  # 改为每次调用都会失败的替身。
        # 用途　模拟不允许拆成局部的共享故障
        # 参数　self 为当前实例，x 为小批输入
        # 返回与影响　抛出 RuntimeError
        # 上下游　全局替身 → _predict → 测试框架捕获
        # 例子与预期　任意输入均使运行错误向上传递。
        def predict_proba(self, x):  # 模拟不允许拆成局部的共享故障。
            raise RuntimeError("resource")  # 共享故障不能被吞掉。

    with pytest.raises(RuntimeError):  # 验证异常保留类型。
        rf._predict(Global(), matrix, np.arange(3), dest, 1, bad)  # 复用同一批输入隔离异常影响。


# 用途　无磁盘组装单条映射
# 参数　sequence 为输入文本，mode 为运行模式，position 为原始序号
# 返回与影响　映射列表和有位置的可算条目
# 上下游　手工序列 → plan_rows → summarize
# 例子与预期　空串返回一个占位行及零个计算位置。
def fixture(sequence, mode="weighted", position=0):  # 无磁盘组装单条映射。
    r = reader.Record(position, "NA", "NA", sequence)  # 名字刻意用字面 NA。
    rows = [dict(zip(c.MAP_FIELDS, map(str, row))) for row, seq in mc.plan_rows(r, mode)]  # 将内存计划模拟成 TSV 的文本列值。
    ready = [row for row in rows if row["plan_status"] == "ready"]  # 只给 ready 分配计算位置。
    return rows, list(enumerate(ready))  # 分开所有行和可计算行。


# 用途　核对三类标签的证据边界
# 参数　无外部参数
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核对三类标签的证据边界 → 断言定位差异
# 例子与预期　用 -k test_partial_and_candidates 选例，仅片段有命中时保留候选，正式计数仍为零。
def test_partial_and_candidates():  # 核对三类标签的证据边界。
    cuts = np.full(21, 0.8)  # 独立设定便于纸算的阈值。
    rows, ids = fixture("A" * 20000)  # 构造两段等权示例。
    assert [r["unit_id"] for r in rows] == ["R000000_S001", "R000000_S002"]  # 单位名按同一记录内的段次序排列。
    for values, reason in [  # 两种原因均可能留下候选。
        ([0.6, 0.1], "full_length_gate_rejected"),  # 均值 0.35，全长未过门。
        ([0.6, 0.8], "below_full_length_label_threshold"),  # 均值 0.7，但局部支持不足以形成正式标签。
    ]:  # 分别核对相同候选的不同来由。
        r = mc.summarize(rows, ids, observations(values, [(0, 0)]), "weighted", cuts)  # 在第一片给出局部命中。
        out.validate_record(r, 0, "weighted")  # 先确认输出满足通用契约。
        assert r["candidate_labels"] == ["Inc18"] and r["fragment_support_reason"] == reason  # 核对候选与相应原因。
        assert r["result"] == "Inc Unclassified" and r["predicted_label_count"] == 0  # 没有正式标签时正式计数为零。
        assert out.format_row(r)[35:37] == ["Inc18", ""]  # 辅助两列分别是有项与已知空。
    data = observations([0.9, 0.9], [(0, 0), (1, 0), (0, 1), (1, 1)])  # 设置两个正式类别。
    r = mc.summarize(rows, ids, data, "weighted", cuts)  # 由等长片段支持两类。
    assert r["predicted_label_count"] == 2 and r["result"] == "Inc18;IncC"  # 正式输出必须按冻结顺序拼接。
    assert out.format_row(r)[35:] == ["", "", ""]  # 没有额外证据时辅助栏为空文本。
    rows, ids = fixture("A" * 10000 + "N" * 10000 + "C" * 10000)  # 三段中同时引入全 N 缺口。
    for positive, expected in [([(0, 0)], "Inc18"), ([], "")]:  # 分别模拟有、无局部支持。
        r = mc.summarize(rows, ids, observations([0.8, 0.75], positive, (1,)), "weighted", cuts)  # 让另一个可算单位发生失败。
        assert r["reason"] == "calculation_failed" and r["status"] == "incomplete"  # 计算失败原因优先于全 N。
        assert r["failed_unit_ids"] == ["R000000_S003"]  # 定位到第三片，不把全 N 误记为失败。
        assert out.format_row(r)[35:] == ["NA", expected, "full_length_incomplete"]  # 保留不完整证据而非候选。
        r["incomplete_fragment_labels"] = None  # 另测不可判断的局部支持。
        assert out.format_row(r)[36] == "NA"  # 未知按 NA 呈现。
    r = mc.summarize(rows, ids, data, "weighted", cuts)  # 去掉计算失败，仅留全 N 缺口。
    assert r["reason"] == "all_n_fragment" and not r["failed_unit_ids"]  # 主因随证据变为全 N 片段。


# 用途　精度回读和空长度
# 参数　tmp_path 为用例临时目录
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 精度回读和空长度 → 断言定位差异
# 例子与预期　用 -k test_binary64_and_empty_length 选例，用 0.3 取代 0.30000000000000004 后拒绝。
def test_binary64_and_empty_length(tmp_path):  # 精度回读和空长度。
    assert [out.number(v) for v in (0, -0.0, 0.5, 0.625, 0.30000000000000004, None)] == [  # 同时测试精确小数、符号零和缺失。
        "0",  # 正零写零。
        "0",  # 负零也写零。
        "0.5",  # 简单分数不补尾零。
        "0.625",  # 保留准确的小数位。
        "0.30000000000000004",  # 不能悄悄显示成 0.3。
        "NA",  # 未知保留单独标记。
    ]  # 位置顺序对应输入。
    for v in (np.inf, np.nan):  # 非有限不等于业务缺失。
        with pytest.raises(c.Error):  # 要求显式拒绝。
            out.number(v)  # 直接验证最小数值接口。
    rows, ids = fixture("")  # 从无内容记录生成计划。
    for raw, expected in [("", "NA"), ("0", "0")]:  # 已知零和未知用不同原文模拟。
        rows[0]["length_bp"] = raw  # 更新映射中的长度单元格。
        obj = mc.summarize(rows, ids, {}, "weighted", None)  # 不需要任何预测数组。
        out.validate_record(obj, 0, "weighted")  # 跳过行允许未知长度。
        assert out.format_row(obj)[4] == expected and out.format_row(obj)[1] == "NA"  # 同时核对长度及字面 NA 文本。
        assert json.loads(c.compact(obj))["length_bp"] == (None if raw == "" else 0)  # 中间 JSON 也要区分空值与整数。
    rows, ids = fixture("A" * 1000)  # 改用可算记录。
    r = mc.summarize(rows, ids, observations([0.75]), "weighted", np.full(21, 0.6))  # 配置确定的一级分数。
    r["stage1_weighted"] = 0.30000000000000004  # 手工加入会暴露舍入的值。
    p = tmp_path / "round.csv"  # 专门用于写后核验。
    with p.open("w", encoding="utf-8-sig", newline="") as stream:  # 按约定写入带文件头的测试表。
        csv.writer(stream).writerows([out.HEADER, out.format_row(r)])  # 写出完整表头和一行。
    out.validate_rows(p, [r], 1, "weighted")  # 正确文本应能回读。
    p.write_bytes(p.read_bytes().replace(b"0.30000000000000004", b"0.3"))  # 只改数值尾部并保持合法文本。
    with pytest.raises(c.Error):  # 近似相等不能替代精确回读。
        out.validate_rows(p, [r], 1, "weighted")  # 修改后的文件应被检测。
    with pytest.raises(c.Error):  # 完整预测必须知道实际长度。
        out.validate_record(dict(r, length_bp=None), 0, "weighted")  # 反例将长度改为未知。
    with pytest.raises(c.Error):  # 分数宽度也不能少一列。
        out.validate_record(dict(r, weighted_scores=[0] * 20), 0, "weighted")  # 传入 20 项而非 21 项。


# 用途　用模拟数据先验写表接口
# 参数　mode 为运行模式，tmp_path 为用例临时目录
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 用模拟数据先验写表接口 → 断言定位差异
# 例子与预期　用 -k test_t6x 选例，两种模式均交付 6×38，行号 4 失败，末条有单个手工命中。
@pytest.mark.parametrize("mode", ["direct", "weighted"])  # 两个模式共享原始六条记录。
def test_t6x(mode, tmp_path):  # 用模拟数据先验写表接口。
    records = list(reader.iter_records(ROOT / "examples/T6.fasta"))  # 读 T6 正文，后续概率人工构造。
    weighted = mode == "weighted"  # 不同模式有不同计算行数。
    data = (  # 用受控结果复现故障口径。
        observations([0.1, 0.9, 0.8, 0.8, 0.8], [(1, 0), (4, 1)], (2, 3))  # 加权有五个特征位置。
        if weighted  # 此处可观察多片段部分失败。
        else (observations([0.1, 0.8, 0.8], [(2, 1)], (1,)))  # 整条只给三个可计算位置。
    )  # 模拟不会替代真实模型验收。
    rows = []  # 收集记录级对象。
    offset = 0  # 跟踪紧凑矩阵的全局偏移。
    for rec in records:  # 按原文件六条顺序运行。
        items = [dict(zip(c.MAP_FIELDS, map(str, row))) for row, _ in mc.plan_rows(rec, mode)]  # 将计划字段转换为表格形式。
        positions = [  # 只为实际计算行给数组位置。
            (offset + i, row) for i, row in enumerate(items) if row["plan_status"] == "ready"  # 当前位置由前面已用行数平移。
        ]  # 本记录的位置表建立完成。
        offset += len(positions)  # 推进到下一记录起点。
        rows.append(mc.summarize(items, positions, data, mode, c.thresholds()))  # 生成待写表的 18 个逻辑字段。
    with c.Progress() as monitor:  # 在真实写出路径下运行。
        out.publish_csv(tmp_path, iter(rows), lambda: iter(rows), 6, mode, monitor)  # 首次写入和回读各用新迭代器。
    with (tmp_path / c.CSV).open(encoding="utf-8-sig") as f:  # 从磁盘独立解析主表。
        values = list(csv.reader(f))  # 取出全部小样本供检查。
    assert len(values) == 7 and all(len(row) == 38 for row in values)  # 表头加六行，所有行列宽一致。
    assert [row[5] for row in values[1:]] == [  # 固定预期而非从待测代码推导。
        "predicted",  # 第一条正常。
        "incomplete" if weighted else "skipped",  # 长记录按两模式得到不同状态。
        "skipped",  # 短记录跳过。
        "unscoreable",  # 全 N 仍在原位置。
        "failed",  # 第五条为可追踪故障。
        "predicted",  # 末条不能因前面失败而丢失。
    ]  # 完成逐条状态检查。
    assert values[5][9:12] == ["NA"] * 3 and values[5][34] == "R000004_S001"  # 失败门控、结果和计数均未知。
    assert values[6][9:12] == ["1", "IncC", "1"]  # 核对人工命中标签和计数。
    if weighted:  # 仅加权有局部支持证据。
        assert values[2][34:37] == ["R000001_S002", "NA", "Inc18"]  # 对照第二单位及不完整标签。
    for bad in (rows[:-1], rows[:2] + rows[1:]):  # 另以缺尾和重复行号破坏输入流。
        with pytest.raises(c.Error):  # 回读应发现两类异常。
            out.validate_rows(tmp_path / c.CSV, bad, 6, mode)  # 总数仍按六行检查。
