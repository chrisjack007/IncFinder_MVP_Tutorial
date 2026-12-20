# 本组检查回执保护、只写表和中断恢复。
# 只改用例专属目录中的合成材料。
# 替身用于检验故障语义，真实资产另验。
# 受控样例与正式计算分别记账。
"""Regression checks for immutable receipts, write-only replay and interrupted input.

Only synthetic fixtures in pytest's per-test directory are changed. Fake estimators
exercise error semantics and never stand in for model qualification.
"""

import contextlib  # 捕获真实入口的两个输出流。
import csv  # 独立核查用户主表。
import errno  # 精确模拟底层读写异常。
import io  # 把终端输出收进内存。
import json  # 还原成功回执对象。
import os  # 检测链接与刻意恢复的文件时间。
from pathlib import Path  # 显式定位受保护对象。

import cli  # 通过统一解析与退出逻辑。
import common as c  # 复用实际的目录、锁和摘要。
import joblib  # 测试中只替换加载点。
import mode_control as mc  # 触发真实的状态管理。
import numpy as np  # 构造可追踪的矩阵值。
import predict_rf as rf  # 检查阶段接口与失败定位。
import pytest  # 使用每例独立的补丁和目录。

MODES = ("direct", "weighted")  # 两条路径必须服从同一保护规则。


# 用途　捕获一次真实解析与分发结果
# 参数　expected 为参考值，args 为位置实参
# 返回与影响　成功返回回执字典，预期失败时无返回值
# 上下游　分步和恢复用例 → cli.main → 核结果
# 例子与预期　合法 step read 返回对象，缺证场景显式期望 21。
def call(*args, expected=0):  # 捕获一次真实解析与分发结果。
    stdout, stderr = io.StringIO(), io.StringIO()  # 分开机器可读摘要与人读进度。
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):  # 限制重定向范围以免影响其他测试。
        rc = cli.main(list(map(str, args)))  # 把路径还原成命令行文本。
    print(  # 为每条测试操作留下可检索的证据。
        c.compact(  # 用统一序列化便于日志解析。
            dict(  # 一条记录绑定预期与观察。
                argv=list(map(str, args)),  # 原始参数顺序可复查。
                rc=rc,  # 实际返回码。
                expected=expected,  # 用例提前规定的返回码。
                last=stderr.getvalue().splitlines()[-1:],  # 只附最后一条错误或进度。
            )  # 保留完整字段集。
        )  # 每次操作一个紧凑对象。
    )  # 证据写到测试输出。
    assert rc == expected, stderr.getvalue()  # 不一致时展开真实错误。
    if not rc:  # 只有成功才有结果对象。
        return json.loads(stdout.getvalue())  # 解析后可供下一步骤使用。


# 用途　给文件、目录、链接分别留证
# 参数　folder 为运行目录
# 返回与影响　相对路径到类型或摘要的字典
# 上下游　安全替换用例 → 前后快照 → 相等断言
# 例子与预期　链接会记录指向文本，不把它视作普通文件。
def snapshot(folder):  # 给文件、目录、链接分别留证。
    return {  # 快照包括目录及链接，不能只看正常文件。
        str(p.relative_to(folder)): (  # 以相对位置定位变化。
            "link:" + os.readlink(p) if p.is_symlink() else c.sha(p) if p.is_file() else "dir"  # 链接读目标，文件比字节，目录记类型。
        )  # 避免跟随链接修改其他内容。
        for p in folder.rglob("*")  # 递归检查测试根的所有对象。
    }  # 前后对比可见非受管文件是否受损。


# 用途　在隔离根中做到指定阶段
# 参数　folder 为运行目录，mode 为运行模式，raw 为输入样本，stop 为断点
# 返回与影响　练习路径
# 上下游　替换或写表测试 → 多次 step → 待测目录
# 例子与预期　缺省全 N 样本会越过模型，写完后有四件。
def practice(folder, mode="direct", raw=None, stop="write"):  # 在隔离根中做到指定阶段。
    if not raw:  # 未指定输入时走零单位路径。
        raw = folder / "empty.fa"  # 只建立模拟输入。
        raw.write_text(">unscored\nNNN\n")  # 全 N 不触发真实模型。
    result = call("step", "prepare", "--mode", mode, "--input", raw, "--out-dir", folder)  # 准备时明确输入与模式。
    directory = Path(result["directory"])  # 从实际回执拿目录。
    for stage in mc.STAGES[1:]:  # 从准备之后开始逐步执行。
        if stage in ("encode", "predict") and not result["unit_count"]:  # 无单位时模型两步均不适用。
            continue  # 仍要继续生成记录和主表。
        call("step", stage, "--source", directory)  # 后续只传已有来源。
        if stage == stop:  # 停在本例指定的真实状态。
            break  # 例如先停在汇总处等待独立写表。
    return directory  # 目录留给故障与保护检查。


# 用途　验证练习替换不会伤及非受管内容
# 参数　tmp_path 为用例临时目录，monkeypatch 为用后恢复的替身管理器，case 为当前场景
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 验证练习替换不会伤及非受管内容 → 断言定位差异
# 例子与预期　用 -k test_replace_integrity 选例，把 CSV 改为带私人文件的目录时应在移动前拒绝。
@pytest.mark.parametrize(  # 枚举同名文件及事务保护场景。
    "case",  # 每次只破坏一个条件。
    [  # 各反例独立准备完整目录。
        "directory",  # 普通文件被换为目录。
        "same_size",  # 改字节不改长度。
        "missing",  # 已登记文件消失。
        "link",  # 指向已有文件的软链。
        "broken_link",  # 目标不存在的软链。
        "hardlink",  # 共享同一实物的另一名字。
        "ancestor",  # 父路径改成链接。
        "receipt",  # 运行回执本身出现额外链接。
        "unmanaged",  # 个人内容占用失效槽位。
        "digest",  # 登记缺少摘要。
        "rollback",  # 提交过程中出现读写错误。
        "late_file",  # 备份中临时出现用户内容。
    ],  # 覆盖移动前、中、后三个时机。
)  # 各场景走同一条替换入口。
def test_replace_integrity(tmp_path, monkeypatch, case):  # 验证练习替换不会伤及非受管内容。
    p = practice(tmp_path)  # 先取得可完整核验的练习。
    note = tmp_path / "outside"  # 把保护哨兵放在练习目录以外。
    note.write_text("protected")  # 后续逐字核对哨兵。
    (p / "notes").write_text("mine")  # 练习内也留一份用户文件。
    target = p / c.CSV  # 选择可能被撤销的主表。
    code = 20  # 一般实物冲突按损坏处理。
    action = "aggregate"  # 重做汇总会影响已有主表。
    if case == "directory":  # 观察目录能否假扮受管文件。
        target.unlink()  # 只撤去合成练习中的主表。
        target.mkdir()  # 换成同名文件夹。
        (target / "personal.txt").write_bytes(b"sentinel")  # 夹入不能被清理的个人内容。
    elif case == "same_size":  # 排除只比较大小的错误做法。
        target.write_bytes(b"!" + target.read_bytes()[1:])  # 只替换首字节。
    elif case == "missing":  # 模拟已登记后消失。
        target.unlink()  # 保留回执中的原有登记。
    elif case in ("link", "broken_link"):  # 验证正常与悬空两类软链接。
        target.unlink()  # 为同名链接腾出测试槽位。
        target.symlink_to(note if case == "link" else tmp_path / "absent")  # 分别指向哨兵和不存在的路径。
    elif case == "hardlink":  # 检测一个对象拥有多个名字。
        (tmp_path / "copy").hardlink_to(target)  # 建立指向测试文件的硬链接。
    elif case == "ancestor":  # 保护目标上方的整个路径。
        action = "prepare"  # 准备会直接影响映射。
        outer = tmp_path / "map"  # 指定测试根中的临时位置。
        (p / "details").rename(outer)  # 移动原详细目录。
        (p / "details").symlink_to(outer, target_is_directory=True)  # 让旧位置通过链接指向它。
    elif case == "receipt":  # 统一回执也必须受保护。
        (tmp_path / "old").hardlink_to(p / "run.json")  # 给回执增加另一个名字。
    elif case == "digest":  # 缺少判断旧对象所需的证据。
        m = c.read_json(p / "run.json")  # 读当前登记对象。
        del m["files"][c.CSV]["sha256"]  # 只拿掉主表内容摘要。
        (p / "run.json").write_text(c.compact(m))  # 把残缺登记写回测试副本。
        code = 21  # 缺必要证据应与内容错误分开。
    elif case == "unmanaged":  # 模拟已失效位置被用户重新使用。
        call("step", "aggregate", "--replace", "--source", p)  # 先合法撤销旧主表。
        target.write_text("not managed")  # 用同名文件写入个人内容。
        code = 12  # 未受管的占位属于不允许的状态。
    before = snapshot(tmp_path)  # 此时才记录测试前现场。
    moves = []  # 追踪是否真正移动过文件。
    original = Path.rename  # 保留正常移动动作。

    # 用途　观察提交现场并在指定位置注入故障
    # 参数　source 为原始来源，dest 为目标位置
    # 返回与影响　实际移动结果，或指定模拟异常
    # 上下游　提交 → 受控移动 → 预检与回滚断言
    # 例子与预期　rollback 时新回执不能移入，预期恢复旧组。
    def observe(source, dest):  # 观察提交现场并在指定位置注入故障。
        moves.append([source.name, dest.name])  # 记录移动对象名称以判断故障时机。
        if case == "rollback" and source.name == "run.json" and ".pending-" in source.parent.name:  # 只截断待提交新回执的位置。
            raise OSError(errno.EIO, "simulated commit interruption")  # 在已有产物移动后模拟磁盘异常。
        result = original(source, dest)  # 其他动作真实执行。
        if case == "late_file" and dest.name == c.CSV and dest.parent.name.startswith(".previous-"):  # 只在旧主表进入备份后插入文件。
            (dest.parent / "foreign").write_text("retain")  # 该内容不属于软件登记。
        return result  # 不改动其余移动语义。

    monkeypatch.setattr(Path, "rename", observe)  # 此用例期间启用操作观察。
    if case == "rollback":  # 只有提交异常应走回滚。
        code = 32  # 读写错误码明确为 32。
    if case == "late_file":  # 清理时出现额外个人内容。
        code = 0  # 受管提交仍可成功，额外文件留下。
    call("step", action, "--replace", "--source", p, expected=code)  # 实际发出一次显式替换。
    after = snapshot(tmp_path)  # 重新读取整个隔离区。
    print(c.compact(dict(case=case, before=before, after=after, moves=moves)))  # 将案例及前后实物状态写到日志。
    if code:  # 拒绝或失败时的共同承诺。
        assert before == after  # 用户和程序文件都不受损。
        assert bool(moves) == (case == "rollback")  # 只有模拟回滚才允许之前有移动。
    else:  # 成功提交但多出未登记件。
        assert next(p.glob(".previous-*/foreign")).read_text() == "retain"  # 不能递归删除备份中的私人内容。
    assert (p / "notes").read_text() == "mine" and note.read_text() == "protected"  # 内外两份笔记始终存在。


# 用途　验证中断前是否已有原身份
# 参数　tmp_path 为用例临时目录，mode 为运行模式，known 为身份是否已知
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 验证中断前是否已有原身份 → 断言定位差异
# 例子与预期　用 -k test_interrupted_identity 选例，未提交准备时即使提供正确原件也应报缺证 21。
@pytest.mark.parametrize("mode", MODES)  # 两种模式分别检查。
@pytest.mark.parametrize("known", [True, False])  # 交叉覆盖已建立与未建立输入身份。
def test_interrupted_identity(tmp_path, mode, known):  # 验证中断前是否已有原身份。
    raw = tmp_path / "records.fa"  # 本次测试原址。
    raw.write_text(">a\nNNN\n")  # 用全 N 避免外部模型干扰。
    copy = tmp_path / "same.fa"  # 保留同内容的迁移副本。
    copy.write_bytes(raw.read_bytes())  # 完整复制原始字节。
    opts = cli.parse(["run", "--input", str(raw), "--mode", mode])  # 创建真实命令参数。
    cfg = c.config(opts)  # 按入口同一优先级生成计划。
    work = mc.allocate(tmp_path, mode, False)  # 申请正式工作区。
    run = mc.new_run(work, opts, cfg, mode, False)  # 构造还没有输入摘要的初态。
    mc.checkpoint(work, run)  # 保存可以模拟中断的初始回执。
    if known:  # 需要已知身份的测试继续准备。
        mc.advance(work, run, "prepare", cfg, c.Progress())  # 真实提交准备阶段。
    ts = raw.stat()  # 保留原始文件时间和尺寸。
    raw.write_text(">z\nNNN\n")  # 仅变更单个标题字符。
    os.utime(raw, ns=(ts.st_atime_ns, ts.st_mtime_ns))  # 恢复原修改时间。
    assert raw.stat().st_mtime_ns == ts.st_mtime_ns and raw.stat().st_size == ts.st_size  # 前提是浅层元数据完全相同。
    args = ["resume", "--source", work]  # 沿本次工作目录发起恢复。
    before = snapshot(work)  # 记录现有可信进度。
    call(*args, "--input", tmp_path / "gone", expected=10)  # 显式缺失路径先报输入错误。
    call(*args, "--input", raw, expected=20 if known else 21)  # 有摘要时判损坏，没摘要则缺证。
    if not known:  # 尚未成功提交原件身份。
        call(*args, expected=21)  # 默认路径不能当作可信原件。
        call(*args, "--input", copy, expected=21)  # 即使是同内容副本也不能补造依据。
        assert snapshot(work) == before and not (tmp_path / "results").exists()  # 原工作区不变且禁止发布。
    else:  # 已经具备可信准备证据。
        conflict = tmp_path / "resource.json"  # 另外构造不匹配的计划。
        c.write_json(conflict, dict(rf_block=17))  # 故意改变预测块大小。
        call(*args, "--config", conflict, expected=12)  # 不能借恢复改变资源计划。
        assert snapshot(work) == before  # 拒绝后保留原进度。
        data = call(*args, "--input", copy)  # 改用与原始身份相符的副本。
        assert data["run_id"] == work.name and data["files"] == 3  # 核原编号和零单位正式件数。
        assert mc.load_run(Path(data["directory"]))["input_sha256"] == c.sha(copy)  # 发布后仍使用最初字节摘要。


# 用途　验证相同大小与时间的内容替换
# 参数　tmp_path 为用例临时目录，mode 为运行模式，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 验证相同大小与时间的内容替换 → 断言定位差异
# 例子与预期　用 -k test_unchanged_timestamp_after_preparation 选例，已准备后同名换字节报 20，不能进入编码。
@pytest.mark.parametrize("mode", MODES)  # 两模式都可能遇到原址换件。
def test_unchanged_timestamp_after_preparation(tmp_path, mode, monkeypatch):  # 验证相同大小与时间的内容替换。
    raw = tmp_path / "records.fa"  # 本次构造有计算单位的文件。
    raw.write_text(">a\n" + "A" * 300 + "\n")  # 长度合规以确保后面需要编码。
    opts = cli.parse(["run", "--input", str(raw), "--mode", mode])  # 解析新建任务。
    cfg = c.config(opts)  # 取本次实际配置。
    work = mc.allocate(tmp_path, mode, False)  # 在测试根建立工作区。
    run = mc.new_run(work, opts, cfg, mode, False)  # 登记最初计划。
    mc.checkpoint(work, run)  # 写初始回执。
    mc.advance(work, run, "prepare", cfg, c.Progress())  # 建立可信输入身份。
    ts = raw.stat()  # 记录来自原件的时间。
    raw.write_text(">b\n" + "A" * 300 + "\n")  # 同大小替换标题。
    os.utime(raw, ns=(ts.st_atime_ns, ts.st_mtime_ns))  # 把时间改回原数值。
    before = snapshot(work)  # 保留已提交的全部实物。
    monkeypatch.setattr(  # 对模型入口设置禁入检查。
        mc.encode_ntv3, "save_features", lambda *a: pytest.fail("must reject before encoding")  # 内容变化必须在到达编码前识别。
    )  # 不触碰真实模型文件。
    call("resume", "--source", work, expected=20)  # 即使未手动改址也要报损坏。
    assert before == snapshot(work)  # 不能因此移动或修改原进度。


# 用途　为单个用例安装独立模型替身
# 参数　monkeypatch 为用后恢复的替身管理器
# 返回与影响　可设置故障和查看调用批量的字典
# 上下游　pytest 夹具 → 实际文件流与模拟矩阵 → 故障验证
# 例子与预期　设 fault='unit'，第二级在首个位置报告可归属失败。
@pytest.fixture  # 每个测试单独建立和还原替身。
def models(monkeypatch):  # 为单个用例安装独立模型替身。
    """Inject synthetic encoded rows and estimator outputs, retaining pipeline I/O."""  # 仅模拟数值来源，保留真实落盘过程。
    cfg = {"fault": None, "blocks": []}  # 共享开关记录本例故障类型和实际批量。

    # 用途　以首列标识行位置的假特征替代编码
    # 参数　out 为暂存目录，units 为单位流，n 为计算单位数，settings 为当前设置，ctx 为阶段上下文，monitor 为进度对象
    # 返回与影响　只在临时目录生成三个文件
    # 上下游　模型夹具 → 二次读取 → 写索引、矩阵和回执
    # 例子与预期　3 条单位的第一列为 0、1、2，宽度仍为 1536。
    def encode(out, units, n, settings, ctx, monitor):  # 以首列标识行位置的假特征替代编码。
        rows = list(units)  # 耗尽真实第二遍生成器。
        assert len(rows) == n  # 不能靠测试夹具吞掉缺行。
        values = np.zeros((n, 1536), "f4")  # 保持本版特征宽度和单精度。
        values[:, 0] = np.arange(n)  # 用第零列保留可观察的行号。
        (out / c.INDEX).parent.mkdir(parents=True)  # 为测试复制实际目录层级。
        with (out / c.INDEX).open("w", newline="") as fh:  # 写出与真实阶段一致的索引位置。
            writer = csv.writer(fh, delimiter="\t", lineterminator="\n")  # 制表符保留列边界。
            writer.writerow(c.INDEX_FIELDS)  # 列序由本版定义。
            writer.writerows((i, u, len(s), h) for i, u, s, h in rows)  # 从原始单位取身份与长度。
        np.save(out / c.FEATURES, values)  # 生成可由实际读取层打开的小矩阵。
        c.write_json(  # 手工组装已知的特征回执。
            out / c.F_META,  # 沿用正式文件名。
            dict(  # 构造完整校验对象。
                ctx,  # 把当前计算上下文纳入。
                shape=[n, 1536],  # 声明矩阵实际大小。
                dtype="float32",  # 声明单精度。
                index_sha256=c.sha(out / c.INDEX),  # 绑定测试索引文件。
                features_sha256=c.sha(out / c.FEATURES),  # 绑定已写矩阵。
            ),  # 与生产流程共用核验。
        )  # 此夹具不代表真实编码数值。

    class Estimator:  # 只模拟模型所需的属性及方法。
        n_features_in_ = 1536  # 输入宽度必须仍能通过校验。
        estimators_ = [None] * 500  # 满足树数量接口，不实际建树。

        # 用途　模拟两阶段模型的接口差别
        # 参数　self 为当前实例，stage 为当前阶段
        # 返回与影响　初始化实例元数据
        # 上下游　替身加载 → 结构核验 → predict_proba
        # 例子与预期　stage=2 时 n_outputs_ 为 21。
        def __init__(self, stage):  # 模拟两阶段模型的接口差别。
            self.stage = stage  # 记住当前模拟的阶段。
            self.n_outputs_ = 1 if stage == 1 else 21  # 模拟单目标和多目标差异。
            self.classes_ = [0, 1] if stage == 1 else [[0, 1]] * 21  # 一级给一种类别表，二级给逐列类别表。

        # 用途　在指定行或阶段制造已知结果
        # 参数　self 为当前实例，x 为小批输入
        # 返回与影响　单个二维概率数组或 21 个数组组成的列表，也可触发异常
        # 上下游　_run_stage → 替身输出 → 真实判定
        # 例子与预期　无额外故障时，首列标记 0 的行得到一级正类 0.75。
        def predict_proba(self, x):  # 在指定行或阶段制造已知结果。
            fault = cfg["fault"]  # 按当前独立用例选择故障。
            cfg["blocks"].append([self.stage, len(x)])  # 留存真实调用时的行数。
            if self.stage == 1:  # 先构造一级门控。
                p = np.where(x[:, 0] == 0, 0.75, 0.125)  # 默认首行过门，其他行正常拒绝。
                if fault == "all_first":  # 制造一级全部失败。
                    p.fill(np.nan)  # 保留失败为未知。
                if fault == "all_second":  # 制造所有单位都会进入下一级的前提。
                    p.fill(0.75)  # 让每一行都过门。
                return np.column_stack([1 - p, p])  # 返回两列互补概率。
            if fault == "shared":  # 模拟跨行共享异常。
                raise RuntimeError("shared estimator failure")  # 不可拆成局部失败。
            if fault == "generic":  # 模拟没有成功对照的普通数值异常。
                raise ValueError("invalid common parameter")  # 无明确单行证据时必须停。
            if fault == "interface":  # 模拟二级返回结构错误。
                return []  # 空列表不满足 21 列契约。
            if fault == "unit":  # 模拟可明确归因到一个位置的异常。
                raise rf.UnitPredictionError("fixture index zero")  # 错误类型本身提供局部依据。
            mat = np.tile([[0.9, 0.1]], (len(x), 1))  # 默认给每行一份二元分数。
            if fault in ("row", "all_second"):  # 分别测试个别及全体无效数值。
                mat[:] = np.nan  # 产生实际不可用返回值。
            return [mat] * 21  # 按输出类别列出 21 个矩阵。

    monkeypatch.setattr(mc.encode_ntv3, "save_features", encode)  # 只在本用例替换模型数值接口。
    monkeypatch.setattr(rf, "verified_assets", lambda *a: {"stage1.joblib": 1, "stage2.joblib": 2})  # 以阶段整数代替资产路径。
    monkeypatch.setattr(joblib, "load", lambda stage, **kw: Estimator(stage))  # 返回相应阶段的受控对象。
    return cfg  # 用例可检查真实调用批量。


# 用途　构造两条同名记录
# 参数　folder 为运行目录，mode 为运行模式
# 返回与影响　FASTA 路径
# 上下游　受控故障用例 → 临时输入 → 练习或整次运行
# 例子与预期　加权时首条 10500 和第二条 300 共三单位。
def sequence_file(folder, mode):  # 构造两条同名记录。
    p = folder / "units.fasta"  # 临时记录不会进入公开样例。
    p.write_text(  # 构造有相同标题的两条输入。
        ">same\n" + "A" * (10500 if mode == "weighted" else 500) + "\n>same\n" + "C" * 300 + "\n"  # 首条长度决定两模式是否分片。
    )  # 不同原序分别编号。
    return p  # 让真实解析层读取此文件。


# 用途　用禁止调用的哨兵验证只写表
# 参数　tmp_path 为用例临时目录，models 为受控模型夹具，mode 为运行模式，nonempty 为是否有可算行，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 用禁止调用的哨兵验证只写表 → 断言定位差异
# 例子与预期　用 -k test_write_no_aggregate 选例，练习初次、覆盖与正式复算都不允许触发汇总。
@pytest.mark.parametrize("mode", MODES)  # 两种模式都核对写表边界。
@pytest.mark.parametrize("nonempty", [False, True])  # 分别有可算单位和没有单位。
def test_write_no_aggregate(tmp_path, models, mode, nonempty, monkeypatch):  # 用禁止调用的哨兵验证只写表。
    raw = sequence_file(tmp_path, mode)  # 先准备通常可计算的样例。
    if not nonempty:  # 零单位组替换为全 N。
        raw.write_bytes(b">none\nNNN\n")  # 保留清晰的记录边界。
    practice_dir = practice(tmp_path, mode, raw, "aggregate")  # 练习先停在有明细但未写表处。
    original = call(  # 正式来源也要主动留存明细。
        "run", "--input", raw, "--mode", mode, "--out-dir", tmp_path, "--export", "record-results"  # 先完整执行合法路径。
    )  # 这些准备操作允许正常汇总。
    p = Path(original["directory"])  # 定位将被只读复用的来源。
    before = snapshot(p)  # 保存源文件全部身份。
    digest = c.sha(practice_dir / c.JSONL)  # 同时核练习明细的原摘要。

    # 用途　把任何非法上游调用变成失败
    # 参数　args 为位置实参，kwargs 为命名实参
    # 返回与影响　若被调用直接失败
    # 上下游　只写表测试 → 汇总接口替身 → 断言
    # 例子与预期　执行 step write 后预期触发 0 次。
    def forbidden(*args, **kwargs):  # 把任何非法上游调用变成失败。
        pytest.fail("write invoked aggregation or record stream")  # 任何隐式重新汇总都会中止测试。

    monkeypatch.setattr(mc, "aggregate", forbidden)  # 禁止从批量汇总入口进入。
    monkeypatch.setattr(mc, "record_stream", forbidden)  # 也禁止重新构建流。
    monkeypatch.setattr(mc, "summarize", forbidden)  # 最小单条计算也受保护。
    for extra in ([], ["--replace"]):  # 首次写表与同目录重做各一次。
        data = call("step", "write", "--source", practice_dir, *extra)  # 沿用同一份明细。
        assert data["files"] == (9 if nonempty else 4)  # 练习依工作量为 9 或 4 件。
        assert c.sha(practice_dir / c.JSONL) == digest  # 两次写表都不能改旧明细。
    res = call("run", "--source", p, "--from-stage", "write", "--out-dir", tmp_path)  # 再从正式来源只复算写表。
    d = Path(res["directory"])  # 检查新发布的目录。
    assert res["files"] == (8 if nonempty else 3) and not (d / c.JSONL).exists()  # 正式少一份明细，保留 8 或 3 件。
    assert snapshot(p) == before and c.sha(p / c.CSV) == c.sha(d / c.CSV) == c.sha(  # 原来源不变，三张表的摘要一致。
        practice_dir / c.CSV  # 第三份对照来自练习路径。
    )  # 不同入口必须保持相同字节。
    print(  # 把场景证据发到测试输出。
        c.compact(  # 保证一行一个对象。
            dict(  # 记录实际比较条件。
                case="write-only",  # 标明只写表路线。
                mode=mode,  # 区分两种模式。
                N=res["unit_count"],  # 记录真实计划行数。
                calls=0,  # 禁入哨兵确认无上游调用。
                input=digest,  # 明细输入身份。
                csv=c.sha(d / c.CSV),  # 新主表内容摘要。
                files=res["files"],  # 正式受管文件数。
                practice=data["files"],  # 练习受管文件数。
            )  # 结束观察对象。
        )  # 完成规范文本。
    )  # 由测试框架保留。


# 用途　发现来源矛盾时不得补算
# 参数　tmp_path 为用例临时目录，issue 为破坏条件，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 发现来源矛盾时不得补算 → 断言定位差异
# 例子与预期　用 -k test_no_fallback_to_aggregate 选例，将明细次序改错后重写摘要，仍要拒绝。
@pytest.mark.parametrize(  # 将九种不可信明细情况独立验证。
    "issue",  # 每次只修改一个条件。
    ["order", "mode", "short", "header", "reason", "deps", "summary", "no_proof", "invalidated"],  # 覆盖身份、次序、依赖和状态。
)  # 预期失败不允许触发汇总修复。
def test_no_fallback_to_aggregate(tmp_path, issue, monkeypatch):  # 发现来源矛盾时不得补算。
    p = practice(tmp_path)  # 从完整练习开始。
    rec = mc.load_run(p)  # 取得内部运行状态。
    records = list(mc.writer.records_from_json(p / c.JSONL))  # 读出可修改的测试记录。
    if issue == "invalidated":  # 先处理主动失效的特殊情况。
        call("step", "prepare", "--source", p, "--replace")  # 重新准备会清除旧下游。
    else:  # 其他场景模拟已有对象受损。
        if issue == "order":  # 记录位置错误。
            records[0]["row_index"] = 1  # 第一行不能声称自己是第二行。
        elif issue == "mode":  # 模式字段冲突。
            records[0]["length_mode"] = "weighted"  # 将整条伪装成加权。
        elif issue == "short":  # 行数不足。
            records = []  # 没有记录但映射仍有效。
        elif issue == "header":  # 标题不再对应输入。
            records[0]["header"] = "spoof"  # 仅更改用户原文。
        elif issue == "reason":  # 准备原因与记录不符。
            records[0]["reason"] = "calculation_failed"  # 将未评分误记为计算失败。
        elif issue == "deps":  # 汇总依赖关系失配。
            rec["stages"]["aggregate"]["inputs"]["prepare"] = "wrong"  # 改动上游准备依据。
        elif issue == "summary":  # 汇总统计与明细冲突。
            rec["summary"]["failed_units"] = 1  # 零单位却声称存在失败。
        (p / c.JSONL).write_text("".join(c.compact(r) + "\n" for r in records))  # 模拟重新生成格式正确的文件。
        rec["files"][c.JSONL] = mc.descriptor(p / c.JSONL)  # 更新登记以穿过单件内容检查。
        rec["summary"]["records_sha256"] = c.sha(p / c.JSONL)  # 同步更换逻辑摘要，仍须检验归属。
        if issue == "no_proof":  # 专门测试缺少必要依据。
            del rec["summary"]["records_sha256"]  # 移除可信明细的逻辑身份。
        (p / "run.json").write_text(c.compact(dict(rec, envelope_sha256=c.signature(rec))))  # 重算外层签名以进入内部检查。
    before = snapshot(p)  # 捕获失败前状态。
    monkeypatch.setattr(mc, "aggregate", lambda *a: pytest.fail("unauthorized fallback"))  # 禁止调用重汇总作为补救。
    args = ["step", "write", "--source", p]  # 按原练习目录只执行写表。
    if issue != "invalidated":  # 失效与已有成品的命令不同。
        args.append("--replace")  # 仅已有成品才显式请求替换。
    call(*args, expected={"no_proof": 21, "invalidated": 12}.get(issue, 20))  # 比较缺证、状态和损坏三类。
    assert snapshot(p) == before  # 拒绝后不能留下局部变更。


# 用途　核对本次生效块大小和回执
# 参数　tmp_path 为用例临时目录，models 为受控模型夹具，mode 为运行模式
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核对本次生效块大小和回执 → 断言定位差异
# 例子与预期　用 -k test_resource_origin 选例，依次指定 1、默认 512 和 2，上游计划不变，预测回执跟随实际调用。
@pytest.mark.parametrize("mode", MODES)  # 核对两个模式分步时的实际资源。
def test_resource_origin(tmp_path, models, mode):  # 核对本次生效块大小和回执。
    raw = sequence_file(tmp_path, mode)  # 建立有足够行数区分批量的样本。
    p = practice(tmp_path, mode, raw, "encode")  # 先形成可信编码组。
    start = mc.load_run(p)  # 记录原始计划。
    cfg = tmp_path / "block.json"  # 建立独立本机设置。
    c.write_json(cfg, dict(rf_block=1))  # 首次显式改为逐条预测。
    for block in (1, 512, 2):  # 再回到默认值和另一块大小。
        models["blocks"].clear()  # 每轮从空调用记录开始。
        extra = [] if block == 1 else ["--replace"]  # 后两轮预测属于覆盖。
        if block != 512:  # 默认场景不明确指定配置。
            cfg.write_text(c.compact(dict(rf_block=block)))  # 写入本次实际块上限。
            extra += ["--config", cfg]  # 以明确路径传给统一入口。
        call("step", "predict", "--source", p, *extra)  # 走完整预测阶段。
        end = mc.load_run(p)  # 读取最新修订。
        s = end["stages"]["predict"]  # 取总回执的预测子段。
        meta = c.read_json(p / c.P_META)  # 取独立预测组回执。
        assert end["plan"] == start["plan"] and end["stages"]["encode"] == start["stages"]["encode"]  # 初始计划与上游编码不应被覆盖。
        assert s["plan"] == meta["plan"] and s["plan"]["rf_block"] == block  # 两个位置都要记录实际值。
        assert meta["config_source"] == s["config_source"]  # 配置来源也要保持一致。
        assert s["config_source"]["sha256"] == (c.sha(cfg) if block != 512 else None)  # 核对显式配置摘要或默认来源。
        first = [n for stage, n in models["blocks"] if stage == 1]  # 提取一级真实收到的批次数组。
        assert sum(first) == end["unit_count"] and max(first) == min(end["unit_count"], block)  # 行数总和和最大块同时符合预期。
        print(  # 保留测试现场。
            c.compact(  # 压缩成单条记录。
                dict(observed=first, stage=meta["plan"], mode=mode, source=s["config_source"])  # 把调用观察、阶段计划和来源放在一起。
            )  # 结束记录。
        )  # 便于与阶段回执比对。
        call("verify", "--source", p)  # 用只读入口再验证当前预测组。


# 用途　确定局部失败与共享故障的边界
# 参数　tmp_path 为用例临时目录，mode 为运行模式，case 为当前场景，models 为受控模型夹具
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 确定局部失败与共享故障的边界 → 断言定位差异
# 例子与预期　用 -k test_failure_scope 选例，单行失败保留其他记录，所有单位失败或共享故障退出 30。
@pytest.mark.parametrize("mode", MODES)  # 两模式分别验证共享与局部故障。
@pytest.mark.parametrize(  # 同一组已有特征切换故障类型。
    "case", ["row", "unit", "all_first", "all_second", "generic", "shared", "interface"]  # 七种情形交叉成十四个用例。
)  # 实际模型表现不由这组数据推断。
def test_failure_scope(tmp_path, mode, case, models):  # 确定局部失败与共享故障的边界。
    raw = sequence_file(tmp_path, mode)  # 使用两条同名输入检查原序。
    models["fault"] = case  # 为当前模拟器选择故障分支。
    stop = case not in ("row", "unit")  # 只有两类有充分证据保留其余结果。
    info = call(  # 通过入口层观察是否交付。
        "run",  # 请求正式运行。
        "--mode",  # 显式指定运行模式。
        mode,  # 按本例选择。
        "--input",  # 指定隔离样本。
        raw,  # 使用刚建的真实文本文件。
        "--out-dir",  # 限制输出位置。
        tmp_path,  # 仅写临时根。
        "--export",  # 导出记录对象供复核。
        "record-results",  # 指定逐行证据。
        expected=30 if stop else 0,  # 预先区分整体失败和可保留情况。
    )  # 后续检查磁盘状态。
    if stop:  # 共享或全部失败。
        assert not (tmp_path / "results").exists()  # 不能出现可供误读的正式目录。
        work = next((tmp_path / ".work").iterdir())  # 定位唯一工作区。
        assert c.read_json(work / "failure.json")["code"] == 30  # 失败报告应记录计算问题。
        assert not (work / c.PROBS).exists() and not (work / c.CSV).exists()  # 不得提交半份概率或不可信 CSV。
        assert mc.load_run(work)["stages"]["predict"]["status"] == "pending"  # 预测阶段不能声称完成。
        return  # 未发布样本不再读取主表。
    p = Path(info["directory"])  # 以下为能够隔离的单行失败。
    call("verify", "--source", p)  # 先通过独立核验。
    meta = c.read_json(p / c.P_META)  # 加载实际失败归属。
    (failed,) = meta["failures"]  # 要求恰有一个故障位置。
    assert meta["gate_count"] == 1 and failed["feature_index"] == 0 and failed["stage"] == 2  # 仅首行进入且失败在二级。
    assert failed["unit_id"] == "R000000_S001" and info["summary"]["failed_units"] == 1  # 失败单位名和统计数均要匹配。
    with np.load(p / c.PROBS) as prob:  # 独立打开实际随版概率包。
        assert prob["stage1"][0] == 0.75 and prob["gate"][0] == 1  # 二级失败不抹掉一级的有效值。
        assert (prob["gate"][1:] == 0).all() and prob["internal_status"][0] == "failed"  # 其他行正常未过门。
        assert (prob["internal_status"][1:] == "Unclassified").all()  # 失败不能扩散到这些有效判断。
        for key in ("stage2", "labels", "external_classified", "external_unclassified"):  # 逐项检查未知应出现的位置。
            assert np.isnan(prob[key][0]).all()  # 失败行不允许补零。
        assert (prob["labels"][1:] == 0).all()  # 有效未过门行的标签为已知零。
    with (p / c.CSV).open(encoding="utf-8-sig") as f:  # 再检查用户层记录状态。
        first, last = list(csv.DictReader(f))  # 同名的两行仍分开。
    assert first["status"] == ("failed" if mode == "direct" else "incomplete")  # 整条为失败，加权有其他有效片段则不完整。
    assert first["reason"] == "calculation_failed" and first["failed_unit_ids"] == failed["unit_id"]  # 保留明确主因及单位。
    assert [first[k] for k in ("gate_pass", "result", "predicted_label_count")] == ["NA"] * 3  # 三项正式判断均不得填零。
    assert last["status"] == "predicted" and last["result"] == "Inc Unclassified"  # 最后一条有效结果仍须交付。
    print(c.compact(dict(fault=case, failure=failed, first=first, last=last)))  # 留存模拟故障的判定证据。


# 用途　用可控时钟核近期速率
# 参数　monkeypatch 为用后恢复的替身管理器，capsys 为输出捕获器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 用可控时钟核近期速率 → 断言定位差异
# 例子与预期　用 -k test_recent_throughput 选例，后一分钟速率为 1 单位每秒和 200 bp 每秒。
def test_recent_throughput(monkeypatch, capsys):  # 用可控时钟核近期速率。
    now = [0.0]  # 用可变对象模拟时钟，无需真实等待。
    monkeypatch.setattr(c.time, "monotonic", lambda: now[0])  # 只替换本例的单调时间。
    p = c.Progress()  # 从模拟零秒建立观察器。
    p.prior = 120  # 假定之前有效运行过两分钟。
    p.tty = False  # 按后台模式判断节奏。
    p.begin("predict.stage1", 200)  # 给一级设置明确的 200 行分母。
    for t, n in ((5, 100), (10, 105), (65, 160), (70, 165)):  # 先快后慢以区分全程和近期速度。
        now[0] = t  # 更新到下一次观测时刻。
        p.tick(n, "batch=5", n * 200)  # 每个模拟单位长 200 bp。
    p.emit()  # 强制输出最后一条。
    obs = p.metrics()["recent_rates"][p.phase]  # 回执与显示应使用同一速度。
    assert obs["rate"] == 1 and obs["bp_per_s"] == 200 and obs["eta_s"] == 35  # 检查近一分钟计数增量与剩余秒数。
    line = capsys.readouterr().err  # 读取标准错误进度流。
    assert "units/s=1.00 bp/s=200.00" in line and "cumulative=190.00s" in line  # 核两种吞吐及累计耗时。
    print(line)  # 将真实生成的进度留在日志。
    p.begin("predict.stage2", 0, "batch=0")  # 切换到没有过门行的二级。
    assert p.rates[p.phase]["eta_s"] is None and p.rates[p.phase]["rate"] is None  # 不能继承一级的速度或分母。
    p.begin("read")  # 读取时总量暂不可得。
    now[0] += 1  # 使间隔足够估算速率。
    p.tick(4)  # 已读四个对象。
    p.emit()  # 明确输出当前阶段。
    assert p.rates[p.phase]["eta_s"] is None and p.rates[p.phase]["rate"] == 4  # 有速度也不能从未知分母推剩余时间。
    now[0] += 70  # 模拟长时间没有工作进展。
    p.tick()  # 记录空闲采样。
    now[0] += 61  # 再跨过整个窗口。
    p.tick()  # 确保旧样本退出。
    assert p.rates[p.phase]["rate"] is None  # 不能沿用早期突发速度。


# 用途　核资源不可用和刷新间隔
# 参数　monkeypatch 为用后恢复的替身管理器，capsys 为输出捕获器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核资源不可用和刷新间隔 → 断言定位差异
# 例子与预期　用 -k test_progress_probe_and_cadence 选例，模拟工具失效时显示 NA，终端与后台分别按各自节奏打印。
def test_progress_probe_and_cadence(monkeypatch, capsys):  # 核资源不可用和刷新间隔。
    now = [0.0]  # 重置独立模拟时间。
    monkeypatch.setattr(c.time, "monotonic", lambda: now[0])  # 让测试可精确控制临界时刻。

    # 用途　让资源探测暂时不可用
    # 参数　a 为位置参数，kw 为命名参数
    # 返回与影响　抛出 OSError
    # 上下游　采样器 → 设备命令替身 → 缺值展示
    # 例子与预期　_sample 遇此错误时保留其他读数。
    def fail(*a, **kw):  # 让资源探测暂时不可用。
        raise OSError("unavailable")  # 模拟系统无法取得设备信息。

    monkeypatch.setattr(c.subprocess, "check_output", fail)  # 仅让外部采样失败。
    for tty, interval in ((True, 1), (False, 60)):  # 区分交互秒级和后台分钟级。
        p = c.Progress()  # 每种节奏重新建实例。
        p.tty = tty  # 指定实际使用的输出类别。
        p._sample()  # 直接触发故障分支。
        p.begin("encode", 8)  # 开始时应先有一条进度。
        assert "gpu_pct=NA" in capsys.readouterr().err  # 不可用不等于观测到零。
        now[0] += interval - 0.1  # 时间略早于刷新阈值。
        p.tick(1)  # 业务仍在前进。
        assert not capsys.readouterr().err  # 此时不应重复打印。
        now[0] += 0.2  # 跨过刷新界限。
        p.tick(2)  # 已有两个单位完成。
        assert "2/8" in capsys.readouterr().err  # 输出应显示真实分子分母。
        assert p.metrics()["sample_period_s"] == (2 if tty else 5)  # 采样间隔和打印间隔分别核。


# 用途　阻止未提交身份的恢复
# 参数　tmp_path 为用例临时目录，mode 为运行模式，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 阻止未提交身份的恢复 → 断言定位差异
# 例子与预期　用 -k test_abort_unsubmitted_prepare 选例，已读完但未提交时，显式提供文件也要拒绝。
@pytest.mark.parametrize("mode", MODES)  # 预检未提交的限制共用。
def test_abort_unsubmitted_prepare(tmp_path, mode, monkeypatch):  # 阻止未提交身份的恢复。
    raw = sequence_file(tmp_path, mode)  # 创建有计算单位的输入。
    original = mc.prepare  # 保留真实准备函数。

    # 用途　只在读完原件和提交之间切断
    # 参数　args 为位置实参
    # 返回与影响　抛出 32
    # 上下游　准备 → 受控异常 → 工作区复核
    # 例子与预期　真实预检已结束，磁盘上的旧回执仍没有输入身份。
    def abort(*args):  # 只在读完原件和提交之间切断。
        original(*args)  # 先完整读取并形成内存状态。
        raise c.Error(32, "after reading, before committing")  # 阻断在提交回执之前。

    monkeypatch.setattr(mc, "prepare", abort)  # 替换为读完即中断的准备入口。
    call("run", "--input", raw, "--mode", mode, "--out-dir", tmp_path, expected=32)  # 通过实际命令入口观察读写失败。
    work = next((tmp_path / ".work").iterdir())  # 取本次残留工作区。
    monkeypatch.setattr(mc, "prepare", original)  # 恢复真实函数再试续跑。
    assert "input_sha256" not in mc.load_run(work)  # 预检结果仍未成为可信身份。
    call("resume", "--source", work, expected=21)  # 缺证时默认定位也不能恢复。
    call("resume", "--source", work, "--input", raw, expected=21)  # 显式给原件同样不能补造。
    assert not (tmp_path / "results").exists()  # 不出现正式目录。


# 用途　核深层目录中的特征组回滚
# 参数　tmp_path 为用例临时目录，mode 为运行模式，models 为受控模型夹具，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核深层目录中的特征组回滚 → 断言定位差异
# 例子与预期　用 -k test_nested_rollback 选例，新回执移动失败后，旧九件应能完整复查。
@pytest.mark.parametrize("mode", MODES)  # 两种模式各自在完整练习上测试。
def test_nested_rollback(tmp_path, mode, models, monkeypatch):  # 核深层目录中的特征组回滚。
    raw = sequence_file(tmp_path, mode)  # 使用可走完全部步骤的受控输入。
    p = practice(tmp_path, mode, raw)  # 建立九件基线。
    before = snapshot(p)  # 取全部旧内容摘要。
    original = Path.rename  # 保留可用于恢复的实际移动动作。

    # 用途　让新回执无法移入
    # 参数　file 为测试文件，to 为移动目标
    # 返回与影响　正常路径返回真实移动结果
    # 上下游　新提交 → 模拟移动异常 → 恢复旧组
    # 例子与预期　来自暂存层的 run.json 触发 EIO，旧件可恢复。
    def crash(file, to):  # 让新回执无法移入。
        if file.name == "run.json" and file.parent.name.startswith(".pending-"):  # 只阻断暂存层向目标移动新回执。
            raise OSError(errno.EIO, "new receipt unavailable")  # 模拟提交尾部故障。
        return original(file, to)  # 已搬走的旧组仍可退回。

    monkeypatch.setattr(Path, "rename", crash)  # 在所有移动操作上安装一次检查。
    call("step", "encode", "--source", p, "--replace", expected=32)  # 重做编码会波及最深的多个子目录。
    assert before == snapshot(p)  # 旧上游与下游应逐件恢复。
    call("verify", "--source", p)  # 回滚后的完整性仍应通过。


# 用途　相同概率也要撤销过期下游
# 参数　tmp_path 为用例临时目录，mode 为运行模式，models 为受控模型夹具
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 相同概率也要撤销过期下游 → 断言定位差异
# 例子与预期　用 -k test_successful_replacement_with_identical_output 选例，替换预测后摘要相同但修订加一，明细与主表失效。
@pytest.mark.parametrize("mode", MODES)  # 两模式都要执行成功后的失效规则。
def test_successful_replacement_with_identical_output(tmp_path, mode, models):  # 相同概率也要撤销过期下游。
    raw = sequence_file(tmp_path, mode)  # 使本例可生成真实结构的概率包。
    p = practice(tmp_path, mode, raw)  # 从完整练习开始。
    source = mc.load_run(p)  # 保存起始修订。
    original = c.sha(p / c.PROBS)  # 独立记录旧概率实物。
    receipt = c.sha(p / "run.json")  # 留存原回执字节身份。
    call("step", "predict", "--source", p, "--replace")  # 重做同样的预测。
    end = mc.load_run(p)  # 读取最新提交。
    assert not (p / c.CSV).exists() and not (p / c.JSONL).exists()  # 汇总和主表必须被撤下。
    assert c.sha(p / c.PROBS) == original and end["revision"] == source["revision"] + 1  # 内容相同也产生一次新修订。
    assert end["history"][-1] == receipt  # 最后的历史指针回到上版。
    assert end["files"][c.CSV]["status"] == end["files"][c.JSONL]["status"] == "invalidated"  # 文件状态明确为主动失效。


# 用途　回滚本身失败时禁止继续发布
# 参数　tmp_path 为用例临时目录，mode 为运行模式，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 回滚本身失败时禁止继续发布 → 断言定位差异
# 例子与预期　用 -k test_forbid_publish_on_rollback_failure 选例，损坏工作区保留标记，缺回执时核验报 21。
@pytest.mark.parametrize("mode", MODES)  # 覆盖两种模式的异常保护。
def test_forbid_publish_on_rollback_failure(tmp_path, mode, monkeypatch):  # 回滚本身失败时禁止继续发布。
    p = practice(tmp_path, mode)  # 建立可以重写主表的目录。
    original = Path.rename  # 其余移动继续使用真实动作。

    # 用途　同时中断提交和恢复回执
    # 参数　file 为测试文件，to 为移动目标
    # 返回与影响　指定路径抛出 I/O 错误
    # 上下游　替换 → 移动失败 → 残留检查
    # 例子与预期　回执离开旧目录后无法放回，事务标记保留。
    def interrupt(file, to):  # 同时中断提交和恢复回执。
        if file.name == "run.json" and file.parent != p:  # 区分向外备份和试图写回的移动。
            raise OSError(errno.EIO, "unrecoverable rename")  # 让放入新回执和恢复旧回执同时失败。
        return original(file, to)  # 允许前面的备份正常形成。

    monkeypatch.setattr(Path, "rename", interrupt)  # 对本例启用不可恢复的移动故障。
    call("step", "write", "--source", p, "--replace", expected=32)  # 重做写表时应收到 I/O 异常。
    assert (p / ".committing").exists()  # 保护标记仍在，不能混用。
    assert not (p / "run.json").exists()  # 验证回执确实没有恢复。
    call("verify", "--source", p, expected=21)  # 缺少可信入口必须报缺证。


# 用途　标记覆盖旧备份清理过程
# 参数　tmp_path 为用例临时目录，mode 为运行模式，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 标记覆盖旧备份清理过程 → 断言定位差异
# 例子与预期　用 -k test_journal_covers_backup_retirement 选例，零单位过程中检查四次提交，解除标记前旧备份应已移走。
@pytest.mark.parametrize("mode", MODES)  # 在两种模式检查标记的释放点。
def test_journal_covers_backup_retirement(tmp_path, mode, monkeypatch):  # 标记覆盖旧备份清理过程。
    original = Path.unlink  # 保留原文件清理动作。
    retired = []  # 收集每次解除保护时的回执身份。

    # 用途　记录每次解除保护前的状态
    # 参数　path 是本测试拦截的 Path.unlink 调用所绑定的待删除文件路径。只有文件名为 .committing 时才在删除前检查旧备份并记录同目录的 run.json 摘要。args 和 kwargs 原样传给原 unlink。
    # 返回与影响　返回原删除操作结果
    # 上下游　提交 → 清理标记 → 核回执身份
    # 例子与预期　若仍有上一组备份就不能提前去掉标记。
    def observe(path, *args, **kwargs):  # 记录每次解除保护前的状态。
        if path.name == ".committing":  # 只观察关键事务标记。
            assert not list(path.parent.glob(".previous-*"))  # 解除前必须清理完正常旧备份。
            retired.append(c.sha(path.parent / "run.json"))  # 保存该时刻的真实回执摘要。
        return original(path, *args, **kwargs)  # 保留已有删除语义。

    monkeypatch.setattr(Path, "unlink", observe)  # 在当前用例临时观察清理顺序。
    source = tmp_path / "none.fa"  # 准备不触发真实计算的材料。
    source.write_text(">empty\nNNNN\n")  # 只有全 N，N 等于零。
    call("run", "--input", source, "--mode", mode, "--out-dir", tmp_path)  # 完整跑到正式发布。
    assert len(set(retired)) == 4  # 初始、准备、汇总和写表共四个提交点。


# 用途　在指定真实提交点暂停只写表复算
# 参数　root 为隔离测试根，mode 为运行模式，raw 为输入样本，stop 为断点，monkeypatch 为用后恢复的替身管理器
# 返回与影响　原结果及中断目录路径
# 上下游　恢复用例 → 来源与中断工作区 → 后续恢复
# 例子与预期　stop='write' 时已有 CSV，仍未移动到正式目录。
def interrupted_write(root, mode, raw, stop, monkeypatch):  # 在指定真实提交点暂停只写表复算。
    """Interrupt only after the real commit returns, before the next operation."""  # 先让真实提交成功，确保留下有效断点。
    result = call(  # 构造确有明细的正式来源。
        "run", "--input", raw, "--mode", mode, "--out-dir", root, "--export", "record-results"  # 明确请求导出以使只写表合法。
    )  # 先完成原始结果。
    source = Path(result["directory"])  # 以后用这个目录作只读输入。
    method = "checkpoint" if stop == "aggregate" else "advance"  # 选择复制完成或写表完成两个时刻。
    original = getattr(mc, method)  # 保留目标方法供中断前真实调用。

    # 用途　在所选调用完成后模拟中断
    # 参数　args 为位置实参，kwargs 为命名实参
    # 返回与影响　抛出 KeyboardInterrupt
    # 上下游　提交成功 → 中断替身 → 捕获点
    # 例子与预期　选择 checkpoint 时已复用汇总，尚无主表。
    def pause(*args, **kwargs):  # 在所选调用完成后模拟中断。
        original(*args, **kwargs)  # 让真实文件与回执提交结束。
        raise KeyboardInterrupt  # 只在返回之后模拟用户中断。

    with monkeypatch.context() as m:  # 把暂停行为限定在发起复算期间。
        m.setattr(mc, method, pause)  # 只替换选中的提交点。
        with pytest.raises(KeyboardInterrupt):  # 预期发生中断而非成功返回。
            call("run", "--source", source, "--from-stage", "write", "--out-dir", root)  # 正式只写表从已有来源开始。
    (work,) = (root / ".work").iterdir()  # 工作区应仅有一个未发布任务。
    receipt = c.read_json(work / "run.json")  # 回读已提交进度。
    assert receipt["from_stage"] == "write"  # 核实没有扩大复算范围。
    assert receipt["stages"]["aggregate"]["status"] == "reused"  # 汇总确实来自复用。
    assert (work / c.CSV).exists() == (stop == "write")  # 仅第二种中断点已有主表。
    return source, work  # 把两个真实目录交给恢复用例。


# 用途　安装五个上游禁用断言
# 参数　patch 为局部替换工具
# 返回与影响　修改当前测试作用域
# 上下游　恢复测试 → 替换入口 → 调用计数约束
# 例子与预期　只写表恢复时连 record_stream 都不得进入。
def ban_computation(patch):  # 安装五个上游禁用断言。
    # 用途　暴露错误回退到计算的行为
    # 参数　args 为位置实参，kwargs 为命名实参
    # 返回与影响　触发即报错
    # 上下游　受控恢复 → 禁用函数 → 测试失败
    # 例子与预期　从已封存汇总恢复应零触发。
    def forbidden(*args, **kwargs):  # 暴露错误回退到计算的行为。
        pytest.fail("write-only resume entered an upstream calculation")  # 任何错误的向上游回退都直接失败。

    for name in ("aggregate", "record_stream", "summarize"):  # 从入口到单条判定共三层都要拦截。
        patch.setattr(mc, name, forbidden)  # 对每个汇总函数安装哨兵。
    patch.setattr(mc.encode_ntv3, "save_features", forbidden)  # 恢复只写表不能编码。
    patch.setattr(rf, "save_prediction", forbidden)  # 也不允许再启动预测。


# 用途　有针对性地改变隔离回执并更新外层签名
# 参数　folder 为运行目录，change 为回执修改操作
# 返回与影响　就地写回测试回执
# 上下游　异常用例 → 人工变化 → 内部一致性检查
# 例子与预期　移除 from_stage 可模拟旧式回执。
def change_receipt(folder, change):  # 有针对性地改变隔离回执并更新外层签名。
    path = folder / "run.json"  # 只定位该隔离组的回执。
    data = c.read_json(path)  # 保留其他字段。
    data.pop("envelope_sha256")  # 去掉外层签名避免自引用。
    change(data)  # 只施加本次指定的变化。
    path.write_text(c.compact(dict(data, envelope_sha256=c.signature(data))))  # 重新封装以便进入深层核验。


# 用途　覆盖新旧两代只写表断点
# 参数　tmp_path 为用例临时目录，models 为受控模型夹具，monkeypatch 为用后恢复的替身管理器，mode 为运行模式，empty 为零单位标记，stop 为断点，legacy 为旧版回执标志
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 覆盖新旧两代只写表断点 → 断言定位差异
# 例子与预期　用 -k test_write_only_restart 选例，两模式、两类工作量和两处断点共 16 种组合，无需模型重算。
@pytest.mark.parametrize("mode", MODES)  # 覆盖整条与加权。
@pytest.mark.parametrize("empty", [False, True])  # 分别使用正常与零单位。
@pytest.mark.parametrize("stop", ["aggregate", "write"])  # 分别在写表前后中断。
@pytest.mark.parametrize("legacy", [False, True])  # 兼容没有显式复算起点的旧回执。
def test_write_only_restart(tmp_path, models, monkeypatch, mode, empty, stop, legacy):  # 覆盖新旧两代只写表断点。
    raw = sequence_file(tmp_path, mode)  # 按模式构造可算输入。
    if empty:  # 另做没有可算单位的情形。
        raw.write_text(">unknown\nNNNN\n>short\n\n")  # 同时保留全 N 和空记录。
    source, work = interrupted_write(tmp_path, mode, raw, stop, monkeypatch)  # 在指定的提交点中断。
    if legacy:  # 只对旧格式组改动字段。
        change_receipt(work, lambda data: data.pop("from_stage"))  # 去掉新版额外登记的起点。
    parents = snapshot(source)  # 留存未改动的来源快照。
    planned = c.read_json(work / "run.json")  # 从磁盘读出原任务条件。
    with monkeypatch.context() as m:  # 限制哨兵到恢复完成。
        ban_computation(m)  # 封锁三个汇总入口与两模型入口。
        result = call("resume", "--source", work)  # 只从已有工作区恢复。
    final = Path(result["directory"])  # 定位发布后的目录。
    done = c.read_json(final / "run.json")  # 回读新位置的历史证据。
    assert result["files"] == (3 if empty else 8) and not (final / c.JSONL).exists()  # 正式件数与本轮工作量相符。
    assert not work.exists() and done["run_id"] == work.name  # 编号不变，原工作区已发布。
    assert all(done[key] == planned[key] for key in ("plan", "input_sha256", "source_run_id"))  # 核对计划、原始身份和来源。
    assert parents == snapshot(source) and c.sha(source / c.CSV) == c.sha(final / c.CSV)  # 来源不变，主表逐字节一致。
    # The independent verifier must also work without access to the export.
    source.rename(tmp_path / "offline")  # 暂时移开原始来源以模拟离线。
    call("verify", "--source", final)  # 独立复查正式结果仍应成功。


# 用途　核恢复依赖证据的拒绝分支
# 参数　tmp_path 为用例临时目录，monkeypatch 为用后恢复的替身管理器，stop 为断点，fault 为异常场景，code 为命令退出码
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核恢复依赖证据的拒绝分支 → 断言定位差异
# 例子与预期　用 -k test_restart_evidence 选例，每个断点测试 20 类问题，来源占用应报 40，不能发布。
@pytest.mark.parametrize("stop", ["aggregate", "write"])  # 同一负例在两个中断时刻分别测试。
@pytest.mark.parametrize(  # 固定一类缺陷对应一个退出码。
    ("fault", "code"),  # 分别提供故障代号和预期。
    [  # 样例只修改隔离材料。
        ("location", 21),  # 缺少来源定位。
        ("source", 21),  # 整个来源不可用。
        ("receipt", 21),  # 来源回执丢失。
        ("registration", 21),  # 缺明细文件登记。
        ("parent_hash", 21),  # 工作区缺原回执身份。
        ("files_type", 20),  # 文件登记容器类型错误。
        ("stages_type", 20),  # 阶段容器类型错误。
        ("history_type", 20),  # 历史记录容器类型错误。
        ("summary_type", 20),  # 汇总必须是对象。
        ("summary_records", 21),  # 缺少记录级计数。
        ("environment", 21),  # 恢复缺环境依据。
        ("plan_type", 20),  # 资源计划结构异常。
        ("identity", 20),  # 来源编号不符。
        ("content", 20),  # 明细内容替换。
        ("missing_file", 20),  # 已记生成的明细却丢失。
        ("link", 20),  # 换为指向别处的链接。
        ("wrong_stage", 20),  # 声称复算自另一个阶段。
        ("state", 12),  # 原任务状态不允许复用。
        ("busy", 40),  # 原目录已被排他占用。
        ("upstream", 20),  # 上游映射内容变动。
    ],  # 每种都不得自动扩大范围。
)  # 两个断点乘二十项独立核对。
def test_restart_evidence(tmp_path, monkeypatch, stop, fault, code):  # 核恢复依赖证据的拒绝分支。
    raw = tmp_path / "source.fa"  # 建立唯一的合成输入。
    raw.write_text(">a\nNNN\n")  # 用零单位隔离来源校验。
    src, work = interrupted_write(tmp_path, "direct", raw, stop, monkeypatch)  # 取得带可信明细的中断任务。
    ban_computation(monkeypatch)  # 任何额外业务计算都应触发失败。
    guard = contextlib.nullcontext()  # 无锁冲突的用例不需要额外持锁。
    if fault == "location":  # 工作区找不到明细地址。
        change_receipt(work, lambda d: d.pop("detail_origin"))  # 仅移除原目录位置字段。
    elif fault == "source":  # 原目录实际离线。
        src.rename(tmp_path / "offline")  # 将测试来源临时移到别处。
    elif fault == "receipt":  # 缺失整个原回执。
        (src / "run.json").unlink()  # 只移除隔离副本文件。
    elif fault == "registration":  # 文件表缺少必要条目。
        change_receipt(src, lambda d: d["files"].pop(c.JSONL))  # 明细仍在但已无法核准。
    elif fault == "files_type":  # 破坏文件清单容器。
        change_receipt(src, lambda d: d.update(files=None))  # 替换成空值。
    elif fault == "stages_type":  # 阶段登记不再是对象。
        change_receipt(src, lambda d: d.update(stages=[{}]))  # 把字典改成列表。
    elif fault == "history_type":  # 破坏修订历史。
        change_receipt(src, lambda d: d.update(history=None))  # 空值不能当作正确的历史列表。
    elif fault == "summary_type":  # 破坏统计结构。
        change_receipt(src, lambda d: d.update(summary="invalid"))  # 文本无法解释封存的计数。
    elif fault == "summary_records":  # 单独删除汇总必备字段。
        change_receipt(src, lambda d: d["summary"].pop("records"))  # 保留其余汇总依据。
    elif fault == "environment":  # 工作区环境信息消失。
        change_receipt(work, lambda d: d.pop("environment"))  # 恢复必须有可比的软件环境。
    elif fault == "plan_type":  # 计划被替换成无效结构。
        change_receipt(work, lambda d: d.update(plan=None))  # 不能自动套入本机配置。
    elif fault == "parent_hash":  # 原始回执摘要丢失。
        change_receipt(work, lambda d: d.pop("source_receipt_sha256"))  # 无法证明来源仍为同一版。
    elif fault == "identity":  # 任务身份被更换。
        change_receipt(work, lambda d: d.update(source_run_id=work.name))  # 签名正确也不代表来源吻合。
    elif fault == "content":  # 原明细字节受损。
        (src / c.JSONL).write_bytes(b"!" + (src / c.JSONL).read_bytes()[1:])  # 同样大小也须被发现。
    elif fault == "missing_file":  # 登记存在而文件丢失。
        (src / c.JSONL).unlink()  # 只删除隔离样本中的明细。
    elif fault == "link":  # 测试同内容软链接。
        detail = src / c.JSONL  # 先定位原明细。
        detail.rename(tmp_path / "outside")  # 移到隔离工作区其他位置。
        detail.symlink_to(tmp_path / "outside")  # 再把原路径链接回去。
    elif fault == "wrong_stage":  # 恢复任务的起点矛盾。
        change_receipt(work, lambda d: d.update(from_stage="aggregate"))  # 修改已保存的阶段选择。
    elif fault == "state":  # 原结果不具备完整发布资格。
        change_receipt(src, lambda d: d.update(flow_status="INCOMPLETE"))  # 更改原流程状态。
    elif fault == "busy":  # 模拟别的程序正在写来源。
        guard = c.lock(src, True)  # 用真实写锁制造竞争。
    elif fault == "upstream":  # 故意破坏原准备映射。
        (src / c.MAP).write_bytes(b"bad")  # 写入无法匹配已登记摘要的内容。
    before = snapshot(tmp_path)  # 先记录故障已存在时的全目录。
    with guard:  # 仅占用场景实际持有额外锁。
        call("resume", "--source", work, expected=code)  # 要求命令准确区分失败原因。
    assert snapshot(tmp_path) == before  # 拒绝不能反向改变受信进度。
    assert not (tmp_path / "results" / work.name).exists()  # 禁止将任何失败组移到正式位置。
