"""Negative controls for receipts, partial computations, CLI exit codes and record identity."""  # 以受控反例测试错误归属和交付保护。

import csv  # 独立解析最终表格。
import errno  # 构造确定的系统错误。
import json  # 直接检查明细类型。
from pathlib import Path  # 临时运行与公开样例分开。

import cli  # 走实际参数解析。
import common as c  # 使用统一退出码和回执定义。
import mode_control as mc  # 观察调度层对故障的反应。
import numpy as np  # 构造指定宽度与精度的矩阵。
import predict_rf as rf  # 直接检验预测前置条件。
import pytest  # 管理预期异常和临时替身。

ROOT = Path(__file__).resolve().parents[1]  # 只从本版读取公开样本。


# 用途　检查长度空值与用户文本
# 参数　tmp_path 为用例临时目录
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 检查长度空值与用户文本 → 断言定位差异
# 例子与预期　用 -k test_unknown_length_and_literal_na 选例，首行长度未知，后两行依次是 0 和 3，首行标题仍为 NA。
def test_unknown_length_and_literal_na(tmp_path):  # 检查长度空值与用户文本。
    raw = tmp_path / "damaged.fasta"  # 将人工破损记录放在独立目录。
    raw.write_bytes(b">NA\nAA\xffG\n>\n>a\nnnn\n")  # 依次构造乱码、空记录和三个小写未知位。
    with c.Progress() as monitor:  # 使用实际监控生命周期。
        opts = cli.parse(  # 故障输入也走统一入口语法。
            [  # 按终端中的词项顺序构造。
                "run",  # 请求正式交付。
                "--input",  # 指定测试原件。
                str(raw),  # 使用本例专属路径。
                "--mode",  # 显式选择模式。
                "weighted",  # 加权下仍须保留全部记录。
                "--out-dir",  # 将结果与工程分开。
                str(tmp_path),  # 本例结束可独立清理。
                "--export",  # 要求额外对象用于中间检查。
                "record-results",  # 保存逐条明细。
            ]  # 完整输入参数就绪。
        )  # 下一步观察调度的实际结果。
        folder = Path(mc.dispatch(opts, c.config(opts), monitor)["directory"])  # 取得本次新建的真正结果目录。
    mapping = list(c.table(folder / c.MAP, c.MAP_FIELDS))  # 先看最早形成的映射。
    assert [r["length_bp"] for r in mapping] == ["", "0", "3"]  # 未知长度、零长度和已知长度不混淆。
    assert [r["reason"] for r in mapping] == [  # 逐条核对主因的优先级。
        "invalid_character",  # 坏字符不等于空记录。
        "empty_sequence",  # 空序列优先于缺标题。
        "all_n_sequence",  # 全 N 优先于太短。
    ]  # 三条必须保持原序。
    objs = [json.loads(s) for s in (folder / c.JSONL).read_bytes().splitlines()]  # 从 JSON 文本独立恢复内部类型。
    assert [r["length_bp"] for r in objs] == [None, 0, 3]  # 空值回到 None，两个已知量为整数。
    with (folder / c.CSV).open(encoding="utf-8-sig") as f:  # 按交付编码打开主表。
        rows = list(csv.DictReader(f))  # 用字段名核对避免错列。
    assert [r["length_bp"] for r in rows] == ["NA", "0", "3"]  # 只有未知长度写成 NA。
    assert [r["header"] for r in rows] == ["NA", "", "a"]  # 原文 NA 和空标题不应被转换。


# 用途　核对入口对错误的分类
# 参数　problem 为注入异常，code 为命令退出码，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核对入口对错误的分类 → 断言定位差异
# 例子与预期　用 -k test_entry_codes 选例，注入内存异常时应返回 31。
@pytest.mark.parametrize(  # 同一入口遍历各类异常。
    "problem,code",  # 预设问题和命令码逐对输入。
    [  # 成功和参数错误由其他用例验证。
        (RuntimeError("uncaught test"), 1),  # 未分类内部错误。
        (MemoryError(), 31),  # 内存不足属于资源问题。
        (OSError(errno.EIO, "test"), 32),  # 系统读写失败。
        (c.Error(10, "test"), 10),  # 输入结构问题。
        (c.Error(11, "test"), 11),  # 环境或资产设置问题。
        (c.Error(12, "test"), 12),  # 动作与当前状态冲突。
        (c.Error(20, "test"), 20),  # 实物校验不一致。
        (c.Error(21, "test"), 21),  # 关键材料缺失。
        (c.Error(30, "test"), 30),  # 计算无法完成。
        (c.Error(40, "test"), 40),  # 目录锁已被占用。
    ],  # 结束十种受控输入。
)  # 每行由测试框架单独执行。
def test_entry_codes(problem, code, monkeypatch):  # 核对入口对错误的分类。
    # 用途　模拟调度异常
    # 参数　args 为位置实参
    # 返回与影响　始终抛出预设问题
    # 上下游　入口 → 被替换的调度 → 统一捕获
    # 例子与预期　传入磁盘 I/O 异常时保留其错误类型。
    def fail(*args):  # 模拟调度异常。
        raise problem  # 在调度边界精确注入目标异常。

    monkeypatch.setattr(mc, "dispatch", fail)  # 只改变本用例调用的分发函数。
    assert cli.main(["verify", "--source", "test"]) == code  # 实际解析合法命令后核对统一捕获结果。


# 用途　所有计算位置都失败时停止
# 参数　monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 所有计算位置都失败时停止 → 断言定位差异
# 例子与预期　用 -k test_all_model_failures_stop 选例，两个计划位置均报错，整体退出 30。
def test_all_model_failures_stop(monkeypatch):  # 所有计算位置都失败时停止。
    import joblib  # 在模型读取点改为测试替身。

    class Model:  # 结构符合约定，故障只出现在运算。
        n_features_in_ = 1536  # 维度检查应先通过。
        n_outputs_ = 1  # 模拟单输出一级模型。
        estimators_ = [None] * 500  # 满足冻结树数检查。

        # 用途　制造无成功对照的计算异常
        # 参数　self 为当前实例，x 为小批输入
        # 返回与影响　始终抛出数值错误
        # 上下游　虚拟模型 → 拆批处理 → 失败范围判断
        # 例子与预期　传入两行后逐行重试也没有成功样本。
        def predict_proba(self, x):  # 制造无成功对照的计算异常。
            raise ValueError("individual invalid output")  # 整批与逐行都出现相同错误。

    monkeypatch.setattr(joblib, "load", lambda *a, **k: Model())  # 用内存对象替代真实文件读取。
    with c.Progress() as monitor, pytest.raises(c.Error) as err:  # 预期整体终止且监控能退出。
        rf._run_stage(  # 从完整阶段入口检验异常聚合。
            {"stage1.joblib": "test"},  # 文件名只作查找键。
            {"stage1": np.full(2, np.nan)},  # 两行概率均从未知开始。
            np.zeros((2, 1536)),  # 保证特征形状合规。
            {"rf_block": 2},  # 两条在同一块中进入。
            {},  # 起初没有失败证据。
            monitor,  # 允许观察阶段进度。
            1,  # 检查第一阶段。
            2,  # 两条都应尝试。
        )  # 没有成功对照不能当局部失败。
    assert err.value.code == 30  # 验证共享计算错误类别。


# 用途　排除重新签过摘要的坏特征
# 参数　tmp_path 为用例临时目录
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 排除重新签过摘要的坏特征 → 断言定位差异
# 例子与预期　用 -k test_corrupt_features_even_if_rehashed 选例，1535 列、双精度、无穷或缺索引均不能进入预测。
def test_corrupt_features_even_if_rehashed(tmp_path):  # 排除重新签过摘要的坏特征。
    f = tmp_path / c.FEATURES  # 在测试根构建特征路径。
    f.parent.mkdir(parents=True)  # 补齐阶段目录。
    idx = tmp_path / c.INDEX  # 索引放在契约指定位置。
    idx.write_text("\t".join(c.INDEX_FIELDS) + "\n0\tA\t200\t" + "a" * 64 + "\n")  # 先写一条结构完整的索引。
    for matrix in [  # 按不同维度分别破坏条件。
        np.zeros((1, 1535), "f4"),  # 少一列。
        np.zeros((1, 1536), "f8"),  # 形状正确但双精度不符。
        np.full((1, 1536), np.inf, dtype="f4"),  # 形状精度正确但数值无限。
        np.zeros((1, 1536), "f4"),  # 准备只破坏索引的正常矩阵。
    ]:  # 每个矩阵独立检验。
        np.save(f, matrix)  # 保存真实 NPY 文件供磁盘接口读。
        if matrix.shape == (1, 1536) and matrix.dtype == np.float32 and np.isfinite(matrix).all():  # 仅最后的正常零矩阵触发此分支。
            idx.write_text("\t".join(c.INDEX_FIELDS) + "\n")  # 只留表头制造末行缺失。
        (tmp_path / c.F_META).write_text(  # 生成对应特征凭证。
            json.dumps(  # 序列化测试用元信息。
                dict(  # 故意让摘要始终与坏实物匹配。
                    features_sha256=c.sha(f),  # 绑定变动后的特征内容。
                    index_sha256=c.sha(idx),  # 同时重算索引摘要。
                    dtype="float32",  # 仍声明约定的单精度。
                    shape=[1, 1536],  # 仍声明足够列宽。
                )  # 完成声明对象。
            )  # 完成 JSON 文本。
        )  # 写好才进入检查。
        with pytest.raises(c.Error):  # 要求结构或内容被识别。
            rf.validate_features(tmp_path, 1)  # 即使摘要正确也不能放行。


# 用途　核限定次数的编号碰撞
# 参数　tmp_path 为用例临时目录，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核限定次数的编号碰撞 → 断言定位差异
# 例子与预期　用 -k test_collision_limit 选例，固定时间与编号后第二次分配应报 12。
def test_collision_limit(tmp_path, monkeypatch):  # 核限定次数的编号碰撞。
    monkeypatch.setattr(mc.uuid, "uuid4", lambda: "same")  # 消除随机部分促使编号必然相同。
    monkeypatch.setattr(mc, "utc", lambda *args: "fixed")  # 同时固定时间部分。
    one = mc.allocate(tmp_path, "direct", True)  # 先创建合法空目录。
    with pytest.raises(c.Error) as exc:  # 已有编号不得被覆盖。
        mc.allocate(tmp_path, "direct", True)  # 再次请求相同模式。
    assert exc.value.code == 12 and not list(one.iterdir())  # 检查状态错误及原目录未受影响。


# 用途　验证编码中断的下游保护
# 参数　tmp_path 为用例临时目录，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 验证编码中断的下游保护 → 断言定位差异
# 例子与预期　用 -k test_mid_encoding_failure_never_predicts 选例，出现未完成的临时文件后，预测不能被调用。
def test_mid_encoding_failure_never_predicts(tmp_path, monkeypatch):  # 验证编码中断的下游保护。
    # 用途　模拟编码写到一半退出
    # 参数　folder 为运行目录，args 为位置实参
    # 返回与影响　留下局部字节后抛错
    # 上下游　替身编码 → 暂存目录 → 调度异常
    # 例子与预期　临时区先出现 partial，再抛出 30。
    def fail(folder, *args):  # 模拟编码写到一半退出。
        (folder / "partial").write_text("partial")  # 模拟中途已写入部分数据。
        raise c.Error(30, "encoding")  # 计算未完成必须整体退出。

    # 用途　捕捉不该发生的预测
    # 参数　args 为位置实参
    # 返回与影响　若触发直接判为失败
    # 上下游　调度 → 预测哨兵 → 用例失败
    # 例子与预期　编码报错时预期调用数为 0。
    def forbidden(*args):  # 捕捉不该发生的预测。
        pytest.fail("no downstream evaluation allowed")  # 一旦调用就给出明确断言失败。

    monkeypatch.setattr(mc.encode_ntv3, "save_features", fail)  # 在编码写出点制造失败。
    monkeypatch.setattr(rf, "save_prediction", forbidden)  # 下游装上不能触发的哨兵。
    assert (  # 测试命令码和落盘状态两部分。
        cli.main(  # 从公开入口运行。
            [  # 参数顺序保持实际形式。
                "run",  # 启动完整自动流程。
                "--input",  # 指定有效输入。
                str(ROOT / "examples/D0.fasta"),  # 使用公开合成样本。
                "--mode",  # 明确模式以排除参数错误。
                "direct",  # 走整条分支。
                "--out-dir",  # 限制输出根。
                str(tmp_path),  # 只使用当前临时目录。
            ]  # 结束模拟命令。
        )  # 接收捕获异常后的结果。
        == 30  # 应归为计算失败。
    )  # 再检查失败时的工作区。
    work = next((tmp_path / ".work").glob("*/run.json")).parent  # 从已提交检查点定位目录。
    assert not (work / c.FEATURES).exists() and not (tmp_path / "results").exists()  # 半成品特征及后续结果不能发布。
    assert c.read_json(work / "failure.json")["code"] == 30  # 诊断记录与退出码一致。
    assert mc.load_run(work)["stages"]["prepare"]["status"] == "completed"  # 保留此前成功的准备依据。


# 用途　核相同字节数下的资产替换
# 参数　tmp_path 为用例临时目录，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核相同字节数下的资产替换 → 断言定位差异
# 例子与预期　用 -k test_invalid_asset_same_size 选例，七个字节换成其他内容也须返回 11。
def test_invalid_asset_same_size(tmp_path, monkeypatch):  # 核相同字节数下的资产替换。
    good = b"trusted"  # 以短字节串模拟可信制品。
    spec = [{"path": "models/rf/stage1.joblib", "size_bytes": len(good), "sha256": c.digest(good)}]  # 生成与这份可信内容相符的清单。
    monkeypatch.setattr(c, "asset_rows", lambda: spec)  # 只替换本例读取的资产清单。
    (tmp_path / "stage1.joblib").write_bytes(b"changed")  # 大小保持相同并改动内容。
    with pytest.raises(c.Error) as err:  # 期望在真正加载之前拒绝。
        c.verified_assets({"rf_dir": str(tmp_path)}, "predict")  # 通过预测阶段接口触发校验。
    assert err.value.code == 11  # 错误属于模型设置。
