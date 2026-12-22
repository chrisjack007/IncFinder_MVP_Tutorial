"""Command grammar, stage controls, data protection and fault injection."""  # 检查命令层、运行状态和文件保护之间的配合。

import errno  # 模拟读写与容量错误。
import gzip  # 只改压缩包元数据以测试输入身份。
import os  # 控制文件时间和相对路径。
import subprocess  # 以另一个进程竞争锁。
import sys  # 子进程沿用相同解释器。
from pathlib import Path  # 精确定位公开材料。

import cli  # 直接验证统一解析函数。
import common as c  # 取本版路径、错误和摘要。
import mode_control as mc  # 调度层执行实际阶段动作。
import pytest  # 提供临时目录和异常断言。

ROOT = Path(__file__).resolve().parents[1]  # 样本位置与当前环境无关。


ACTIONS = [  # 同一动作按首次与已有来源划成不同场景。
    "run",  # 首次正式运行。
    "run",  # 主动复算。
    "resume",  # 沿原编号恢复。
    "verify",  # 只读核验。
    "step read",  # 读取原始记录。
    "step prepare",  # 建立练习。
    "step prepare",  # 保留身份重新准备。
    "step encode",  # 从映射生成特征。
    "step predict",  # 从索引和矩阵产生预测。
    "step aggregate",  # 汇总记录明细。
    "step write",  # 把可信明细写成主表。
]  # 以上共 11 行。
FLAGS = [  # 列顺序与批准参数矩阵一致。
    "--input",  # 原始输入位置。
    "--mode",  # 首次选择模式。
    "--source",  # 既有结果或中断任务。
    "--out-dir",  # 新运行根。
    "--config",  # 本机资源配置。
    "--device",  # 编码设备。
    "--batch-size",  # 每批单位上限。
    "--from-stage",  # 复算起点。
    "--scope",  # 只读核验范围。
    "--export",  # 可选附加材料。
    "--row-index",  # 读取时指定原始位置。
    "--replace",  # 显式授权替换当前练习步骤。
    "--help",  # 帮助本身也要正确退出。
]  # 合计十三列。
VALUES = [  # 每列给一个解析时合法的代表值。
    "x.fa",  # 不要求在解析测试中实际打开此文件。
    "weighted",  # 选择支持片段导出的模式。
    "src",  # 已有来源的占位文本。
    "out",  # 新根的占位文本。
    "local.json",  # 本机文件名。
    "cuda",  # 只核语法，不探测显卡。
    "2",  # 正整数批量。
    "prepare",  # 从准备开始可接受全部资源选项。
    "all",  # 核验所有适用材料。
    "fragments",  # 加权场景允许额外片段。
    "0",  # 第一条记录是零基。
    None,  # 替换开关不带值。
    None,  # 帮助开关不带值。
]  # 列下标须与参数列表一致。
# Each row covers 13 switches. 继 is inherited and cannot be overridden.
MATRIX = [  # 必、选、条、继、禁依次表示必需、可选、有条件、继承及禁止。
    "必必禁选选选选禁禁条禁禁选",  # 新任务要求文件和模式。
    "条继必选选条条必禁条禁禁选",  # 复算指定来源及起点。
    "条继必继选继继禁禁继禁禁选",  # 恢复时继承原计划。
    "选继必禁选禁禁禁选禁禁禁选",  # 核验可按阶段选范围。
    "必禁禁禁选禁禁禁禁禁选禁选",  # 单独读允许选行。
    "必必禁选选禁禁禁禁条禁禁选",  # 首次准备必须区分模式。
    "条继必继选禁禁禁禁条禁必选",  # 重新准备沿用来源并要求替换。
    "条继必继选选选禁禁禁禁条选",  # 编码可选择设备与批量。
    "禁继必继选禁禁禁禁禁禁条选",  # 预测不再接收编码参数。
    "禁继必继选禁禁禁禁禁禁条选",  # 汇总只用已有上游。
    "禁继必继选禁禁禁禁禁禁条选",  # 写表不重新读取原始记录。
]  # 用独立预期检验解析器。


# 用途　由矩阵行和参数集合构造指令
# 参数　i 为位置，selected 为被选参数
# 返回与影响　按命令顺序的词项列表
# 上下游　参数化用例 → arguments → cli.parse
# 例子与预期　第 0 行选 0、1 列，得到带输入与 weighted 模式的新任务。
def arguments(i, selected):  # 由矩阵行和参数集合构造指令。
    args = ACTIONS[i].split()  # 分步动作拆成两个词项。
    for column in sorted(selected):  # 按批准列序生成稳定命令。
        args.append(FLAGS[column])  # 加入当前待测的长参数。
        if VALUES[column]:  # 只有需要值的参数才接值。
            args.append(VALUES[column])  # 与参数保持相邻。
    return args  # 交给解析器，尚未运行模型。


# 用途　遍历 11 个场景与 13 个参数
# 参数　row 为动作行，col 为参数列
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 遍历 11 个场景与 13 个参数 → 断言定位差异
# 例子与预期　用 -k test_cli_cell 选例，首行移除 mode 报 2，帮助选项则正常结束。
@pytest.mark.parametrize("row,col", [(i, j) for i in range(11) for j in range(13)])  # 交叉产生 143 个独立测试编号。
def test_cli_cell(row, col):  # 遍历 11 个场景与 13 个参数。
    mandatory = {k for k, v in enumerate(MATRIX[row]) if v == "必"}  # 先找到本行动作的最小必需集合。
    flag = MATRIX[row][col]  # 当前格决定是否应接收。
    options = arguments(row, mandatory | {col})  # 加入受测列，集合避免必填项重复。
    if flag in "继禁" or col == 12:  # 继承项不可重复传入，帮助另看成功码。
        with pytest.raises(SystemExit) as code:  # 捕获解析器主动退出。
            cli.parse(options)  # 仅执行命令语法检查。
        assert code.value.code == (0 if col == 12 else 2)  # 区分帮助成功与错误组合。
    else:  # 其余格用代表性合法组合。
        args = cli.parse(options)  # 解析成功后得到属性对象。
        assert getattr(args, FLAGS[col][2:].replace("-", "_")) is not None  # 将终端短横线还原成属性下划线。
        if flag == "必":  # 必需项还要单独测缺失。
            with pytest.raises(SystemExit) as code:  # 确认会主动停止。
                cli.parse(arguments(row, mandatory - {col}))  # 删去这一个必需选项。
            assert code.value.code == 2  # 不能默默补齐缺失选项。


# 用途　排除废弃命令和冲突组合
# 参数　bad 为非法指令
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 排除废弃命令和冲突组合 → 断言定位差异
# 例子与预期　用 -k test_bad_options 选例，单独 rerun 和负 row-index 都返回 2。
@pytest.mark.parametrize(  # 补充单格测试无法表达的组合限制。
    "bad",  # 每项作为完整错误用例。
    [  # 以下指令只送参数解析器。
        "rerun",  # 主动复算应从 run 进入。
        "prepare",  # 准备只能在 step 下。
        "aggregate",  # 独立汇总也需带 step。
        "run --input x --mode weight",  # 拒绝不完整的模式拼写。
        "step read --input a --row-index -1",  # 位置不能为负。
        "run --input x --mode direct --export fragments",  # 整条模式没有片段导出。
        "run --input x --mode weighted --export run",  # 回执默认提供，不能申请该导出。
        "run --source x --from-stage write --export record-results",  # 只写表不能额外生成汇总。
        "run --source x --from-stage aggregate --device cpu",  # 汇总不涉及编码设备。
        "run --source y --from-stage predict --batch-size 1",  # 从预测开始不能改变编码批量。
        "step encode --source x --batch-size 0",  # 批量上限须大于零。
        "step predict --source x --force",  # 不允许通用强制覆盖。
        "step prepare --source x",  # 已有来源重做准备须带替换。
        "step read --inp a",  # 不接受业务参数前缀简写。
        "step read --input a --overwrite",  # 读取不能覆盖已有结果。
        "step prepare --source x --replace --mode direct",  # 重新准备不能重选模式。
        "run --input x --mode direct --device gpu",  # 拒绝非约定的设备名。
        "run --source a --from-stage encode --export fragments",  # 只执行编码不能重新导出片段。
    ],  # 用例不能意外进入实际计算。
)  # 统一预期为参数错误。
def test_bad_options(bad):  # 排除废弃命令和冲突组合。
    with pytest.raises(SystemExit) as rc:  # 捕获解析阶段退出。
        cli.parse(bad.split())  # 按预先准备好的简单词项分开。
    assert rc.value.code == 2  # 不允许退化成内部异常。


class Silent:  # 使用无时间波动的监控替身。
    phase = "test"  # 阶段开始前的测试标记。

    # 用途　捕获模拟监控阶段
    # 参数　self 为当前实例，args 为位置实参
    # 返回与影响　仅更新阶段名
    # 上下游　调度 → 轻量观察器 → 故障定位
    # 例子与预期　begin('prepare',10) 后 phase 为 prepare。
    def begin(self, *args):  # 捕获模拟监控阶段。
        self.phase = args[0]  # 记录业务实际进入的阶段。

    # 用途　避开监控等待
    # 参数　self 为当前实例，args 为位置实参
    # 返回与影响　无返回值
    # 上下游　阶段循环 → 空监控 → 继续
    # 例子与预期　tick(1) 不访问显卡。
    def tick(self, *args):  # 避开监控等待。
        pass  # 屏蔽刷新，无需等待。

    # 用途　屏蔽不属于本用例的进度输出
    # 参数　self 为当前实例
    # 返回与影响　无返回值
    # 上下游　阶段完成 → 空监控 → 断言
    # 例子与预期　emit() 不打印日志。
    def emit(self):  # 屏蔽不属于本用例的进度输出。
        pass  # 不修改任何受测产物。

    # 用途　提供可重复的时间数据
    # 参数　self 为当前实例
    # 返回与影响　固定用时字典
    # 上下游　回执写入 → 测试监控 → 流程检查
    # 例子与预期　metrics() 产生 1 秒，此值不可当实测时间。
    def metrics(self):  # 提供可重复的时间数据。
        return {"elapsed_s": 1.0}  # 让回执有确定的模拟有效时间。


# 用途　让多个小测试走同一实际调度
# 参数　args 为位置实参
# 返回与影响　命令摘要
# 上下游　测试参数 → 解析和配置 → dispatch
# 例子与预期　用 step read 和 Q0 作输入可取得记录概况。
def act(*args):  # 让多个小测试走同一实际调度。
    opts = cli.parse([str(x) for x in args])  # 路径参数转换为终端收到的文本。
    return mc.dispatch(opts, c.config(opts), Silent())  # 仍使用真实配置核验与业务分发。


# 用途　检查一条非法操作的精确错误码
# 参数　code 为命令退出码，args 为位置实参
# 返回与影响　无返回值
# 上下游　负例 → act → 捕获异常
# 例子与预期　预期 12 而实际 20 时断言失败。
def expect(code, *args):  # 检查一条非法操作的精确错误码。
    with pytest.raises(c.Error) as caught:  # 要求是明确的业务拒绝。
        act(*args)  # 尝试给定的操作。
    assert caught.value.code == code, str(caught.value)  # 保留实际异常文本便于排查。


# 用途　对比操作前后目录
# 参数　p 为受查路径
# 返回与影响　相对文件名到摘要的字典
# 上下游　保护测试 → 逐件摘要 → 差异检查
# 例子与预期　多出 notes.txt 后快照增加一项。
def snap(p):  # 对比操作前后目录。
    return {str(f.relative_to(p)): c.sha(f) for f in p.rglob("*") if f.is_file()}  # 对比全部文件的相对名和内容摘要。


# 用途　用指定输入建立练习
# 参数　tmp 为临时根，mode 为运行模式，file 为测试文件，extra 为补充项
# 返回与影响　练习路径
# 上下游　隔离根 → step prepare → 后续分步
# 例子与预期　默认 Z 准备两件，两个模型阶段不适用。
def start(tmp, mode="weighted", file=None, *extra):  # 用指定输入建立练习。
    return Path(  # 统一把回执目录还原为路径。
        act(  # 调用真实分步逻辑。
            "step",  # 用单步避免带出后续计算。
            "prepare",  # 仅准备工作目录。
            "--input",  # 指定输入。
            file or ROOT / "examples/Z.fasta",  # 缺省使用没有可算单位的公开样例。
            "--mode",  # 明确选择模式。
            mode,  # 由当前用例决定。
            "--out-dir",  # 结果放在临时根。
            tmp,  # 不同用例互相隔离。
            *extra,  # 允许测试选择附加导出。
        )["directory"]  # 从回执获取真实编号。
    )  # 不靠猜测目录名称。


# 用途　核零单位的练习修订链
# 参数　tmp_path 为用例临时目录，mode 为运行模式
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核零单位的练习修订链 → 断言定位差异
# 例子与预期　用 -k test_zero_and_history 选例，两件到三件再四件，重做汇总后主表失效。
@pytest.mark.parametrize("mode", ["direct", "weighted"])  # 检查两种模式共用的零单位规则。
def test_zero_and_history(tmp_path, mode):  # 核零单位的练习修订链。
    root = tmp_path / "out"  # 建立独立运行根。
    p = start(root, mode)  # 首次准备只产生两件。
    note = p / "notes.txt"  # 增加一份模拟私人笔记。
    note.write_text("keep")  # 写入可检查哨兵。
    prior = []  # 累积历史回执摘要。
    assert len(snap(p)) == 3  # 目录三件中只有两件受管。
    for rev, stage in enumerate(["aggregate", "write"], 2):  # 跳过不适用的两步。
        prior.append(c.sha(p / "run.json"))  # 每次提交前先取旧回执身份。
        r = act("step", stage, "--source", p)  # 完成一步就停。
        assert r["revision"] == rev and r["files"] == rev + 1  # 核修订号及受管件数。
        assert mc.load_run(p)["history"] == prior  # 历史按成功提交顺序延伸。
    for wrong in ["predict", "encode"]:  # 尝试强行执行无单位的模型阶段。
        expect(12, "step", wrong, "--source", p)  # 不允许实际运行。
        expect(12, "verify", "--scope", wrong, "--source", p)  # 也不允许虚报单独核验通过。
    expect(12, "step", "write", "--source", p)  # 写表已有结果须明确替换。
    assert act("step", "write", "--source", p, "--replace")["files"] == 4  # 合法重写不额外保留版本。
    assert act("step", "aggregate", "--source", p, "--replace")["files"] == 3  # 重新汇总使旧主表失效。
    assert not (p / c.CSV).exists()  # 核查物理文件已撤下。
    expect(12, "verify", "--scope", "write", "--source", p)  # 明确核验失效写表应拒绝。
    assert act("verify", "--source", p)["flow_status"] == "INCOMPLETE"  # 全量仅检查当前可用进度。
    assert note.read_text() == "keep"  # 用户文件不属于下游。
    assert act("step", "prepare", "--source", p, "--replace")["files"] == 2  # 重新准备只剩准备阶段受管文件。
    assert not (p / c.JSONL).exists()  # 旧明细不再可见。


# 用途　核零单位正式复算
# 参数　tmp_path 为用例临时目录，mode 为运行模式
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 核零单位正式复算 → 断言定位差异
# 例子与预期　用 -k test_zero_formal_recompute 选例，首次三件，导出明细四件，只写表新结果三件。
@pytest.mark.parametrize("mode", ["direct", "weighted"])  # 两模式的正式复算共享来源规则。
def test_zero_formal_recompute(tmp_path, mode):  # 核零单位正式复算。
    args = ["run", "--input", ROOT / "examples/Z.fasta", "--mode", mode, "--out-dir", tmp_path]  # 准备零单位正式运行的公共参数。
    p = Path(act(*args)["directory"])  # 实跑取得交付路径。
    assert len(snap(p)) == 3  # 默认正式仅三件。
    expect(12, "step", "write", "--source", p, "--replace")  # 练习动作不得覆盖正式目录。
    expect(12, "run", "--source", p, "--from-stage", "write", "--out-dir", tmp_path)  # 没有明细无法从写表开始。
    route = ["run", "--source", p, "--from-stage", "aggregate", "--out-dir", tmp_path]  # 从汇总起点重新产生明细。
    before = snap(p)  # 先记录原目录证据。
    r = Path(act(*route, "--export", "record-results")["directory"])  # 本次明确要求额外文件。
    assert len(snap(r)) == 4 and snap(p) == before  # 原来源保持不变。
    assert not (r / c.MAP).samefile(p / c.MAP)  # 映射必须完整复制，不得共用实物。
    before = snap(r)  # 再把带明细的目录当新来源。
    new = Path(  # 单独取下一次新路径。
        act("run", "--source", r, "--from-stage", "write", "--out-dir", tmp_path)["directory"]  # 本次仅执行写表。
    )  # 保留前一个结果。
    assert snap(r) == before and len(snap(new)) == 3 and not (new / c.JSONL).exists()  # 新目录不附送上游明细。
    assert mc.load_run(new)["source_run_id"] == r.name  # 直接来源编号可以追查。
    act("verify", "--source", new)  # 无明细的新结果仍可常规复核。
    (r / c.JSONL).unlink()  # 在隔离副本中模拟已登记后丢失。
    expect(20, "run", "--source", r, "--from-stage", "write", "--out-dir", tmp_path)  # 此时属于内容损坏。
    (r / "run.json").unlink()  # 再模拟关键回执丢失。
    expect(21, "run", "--source", r, "--from-stage", "write", "--out-dir", tmp_path)  # 这次应区分为缺证。


# 用途　改变输入地址和隐藏字节变化
# 参数　tmp_path 为用例临时目录，mode 为运行模式
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 改变输入地址和隐藏字节变化 → 断言定位差异
# 例子与预期　用 -k test_migration_and_hidden_changes 选例，合法迁移成功，质量字节变更即使日期恢复仍被发现。
@pytest.mark.parametrize("mode", ["direct", "weighted"])  # 原文件身份约束不依赖运行模式。
def test_migration_and_hidden_changes(tmp_path, mode):  # 改变输入地址和隐藏字节变化。
    f = tmp_path / "original"  # 本例原文件。
    raw = (ROOT / "examples/Q0.fastq").read_bytes()  # 使用质量信息可独立变动的格式。
    f.write_bytes(raw)  # 按原字节复制样本。
    p = start(tmp_path, mode, f)  # 获得实际预检信息。
    state = mc.load_run(p)  # 在内存中模拟旧定位方式。
    state["prepare"]["input_path"] = os.path.relpath(f, p)  # 历史相对路径以回执为基准。
    state.pop("actual_path")  # 去掉绝对位置以实际覆盖后备逻辑。
    assert mc.locate(p, state) == f  # 应回到初始原件。
    copy = tmp_path / "copy"  # 模拟改名迁移。
    copy.write_bytes(raw)  # 仅改变路径。
    assert mc.locate(p, state, copy) == copy  # 显式位置优先。
    assert list(mc.iter_units(copy, p, state))  # 相同内容的计划仍能重读。
    bad = tmp_path / "notfound"  # 准备不存在的文件位置。
    expect(10, "verify", "--source", p, "--input", bad)  # 只读复查不能静默回退。
    expect(10, "step", "prepare", "--source", p, "--replace", "--input", bad)  # 覆盖准备也不能忽略错址。
    copy.write_bytes(raw.replace(b"!", b"?", 1))  # 只改变一个质量字符。
    expect(20, "verify", "--source", p, "--input", copy)  # 相同序列并不表示输入文件相同。
    expect(20, "step", "encode", "--source", p, "--input", copy)  # 进入模型前就应拦截。
    stat = f.stat()  # 保留原修改时间。
    f.write_bytes(copy.read_bytes())  # 原址换成同长度文件。
    os.utime(f, ns=(stat.st_atime_ns, stat.st_mtime_ns))  # 恢复时间以穿过浅层检查。
    with pytest.raises(c.Error, match="Second pass"):  # 必须由第二遍全字节核验发现。
        list(mc.iter_units(f, p, state))  # 消费到流末尾。
    f.write_bytes(gzip.compress(raw, mtime=1))  # 先以固定时间戳压缩输入。
    r = start(tmp_path, mode, f)  # 以第一份压缩文件建任务。
    copy.write_bytes(gzip.compress(raw, mtime=2))  # 换压缩时间但保留解压内容。
    expect(20, "step", "prepare", "--source", r, "--replace", "--input", copy)  # 原始压缩字节变更不可直接覆盖。
    assert act("verify", "--source", r)["revision"] == 1  # 失败没有推进修订。


# 用途　确认重读覆盖尾部与未计算记录
# 参数　tmp_path 为用例临时目录
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 确认重读覆盖尾部与未计算记录 → 断言定位差异
# 例子与预期　用 -k test_tail_and_skipped_identity 选例。此处单独构造三条记录，末条 NN 为全 N，状态 unscoreable。改为 NC 后重读会检出差异，替换返回 20。恢复 NN 后可再次准备并按本次要求撤下旧导出。
def test_tail_and_skipped_identity(tmp_path):  # 确认重读覆盖尾部与未计算记录。
    f = tmp_path / "raw"  # 只对隔离文件改动末尾。
    f.write_text(">bad\nA\n>a\n" + "G" * 600 + "\n>b\nNN\n")  # 三条独立测试记录依次为 skipped、ready、unscoreable。末条 NN 与 T6 的 F one 是不同材料。
    p = start(tmp_path, "weighted", f, "--export", "fragments")  # 显式选择导出片段。
    assert (p / c.FRAG).exists()  # 确认旧导出确实存在。
    old = mc.load_run(p)  # 加载准备事实。
    f.write_bytes(f.read_bytes().replace(b"NN", b"NC"))  # 将最后一条从 NN 改成 NC，长度不变，内容和计划原因已改变。
    with pytest.raises(c.Error, match="Record or unit"):  # 要定位到原始记录或单位不一致。
        list(mc.iter_units(f, p, old))  # 唯一的 ready 单位之后仍要核验末条，耗尽迭代器时能检出改动。
    expect(20, "step", "prepare", "--source", p, "--replace")  # 内容变更禁止覆盖准备。
    assert (p / c.FRAG).exists()  # 失败应保留旧片段。
    f.write_bytes(f.read_bytes().replace(b"NC", b"NN"))  # 把输入还原。
    act("step", "prepare", "--source", p, "--replace")  # 本次不要求额外导出。
    assert not (p / c.FRAG).exists()  # 合法提交后撤下过期片段。


# 用途　验证提交中途失败能复原
# 参数　tmp_path 为用例临时目录，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 验证提交中途失败能复原 → 断言定位差异
# 例子与预期　用 -k test_transaction_rollback_and_journal 选例，移动时模拟 I/O 错误，应保持目录摘要相同。
def test_transaction_rollback_and_journal(tmp_path, monkeypatch):  # 验证提交中途失败能复原。
    p = start(tmp_path)  # 建立零单位练习。
    act("step", "aggregate", "--source", p)  # 补齐明细。
    act("step", "write", "--source", p)  # 写出原主表。
    before = snap(p)  # 保留全部文件摘要。
    original = Path.rename  # 保留真实移动函数供其他位置使用。
    hit = []  # 记录是否确实命中注入点。

    # 用途　只在特定回执移动处失效一次
    # 参数　src 为移动源，target 为目标位置
    # 返回与影响　其他情况返回原移动结果
    # 上下游　替换模拟 → 移动系统调用 → 回滚
    # 例子与预期　命中目标抛一次 EIO，随后的恢复操作允许通过。
    def fail_once(src, target):  # 只在特定回执移动处失效一次。
        if not hit and src.name == "run.json" and src.parent != p:  # 将异常限制在指定回执移动。
            hit.append(str(src))  # 留存第一次触发的路径。
            raise OSError(errno.EIO, "commit interruption")  # 模拟设备 I/O 错误。
        return original(src, target)  # 恢复时仍可正常移动。

    monkeypatch.setattr(Path, "rename", fail_once)  # 只在当前测试范围替换移动操作。
    with pytest.raises(OSError):  # 确认异常并未被吞掉。
        act("step", "aggregate", "--source", p, "--replace")  # 重做汇总触发整组替换。
    assert hit and snap(p) == before  # 验证确实触发并回到原状态。
    (p / ".committing").write_text("{}")  # 模拟存在未解决的提交标记。
    expect(20, "verify", "--source", p)  # 不允许只读混合材料。
    expect(20, "step", "write", "--source", p, "--replace")  # 也不能再写入一版结果。


# 用途　实测独立进程间的锁
# 参数　tmp_path 为用例临时目录
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 实测独立进程间的锁 → 断言定位差异
# 例子与预期　用 -k test_workspace_concurrency 选例，读读可并存，写冲突返回 40。
def test_workspace_concurrency(tmp_path):  # 实测独立进程间的锁。
    p = start(tmp_path)  # 为并发进程提供同一目录。

    # Separate interpreter, different file descriptor, immediate non-blocking request.
    # 用途　另启解释器竞争同一目录
    # 参数　args 为位置实参
    # 返回与影响　外部进程整数返回值
    # 上下游　父进程持锁 → 子进程 CLI → 观察退出
    # 例子与预期　已持写锁时调用 verify 得到 40。
    def call(*args):  # 另启解释器竞争同一目录。
        return subprocess.run(  # 用独立文件描述符验证进程间锁。
            [sys.executable, str(ROOT / "scripts/cli.py"), *args, "--source", p],  # 同一解释器运行实际命令。
            capture_output=True,  # 收集终端文本以免干扰其他断言。
            timeout=15,  # 长期等待代表没有立刻拒绝。
        ).returncode  # 只比较子进程退出码。

    with c.lock(p, False):  # 父进程先持共享读锁。
        assert call("verify") == 0  # 另一读者可以通过。
        assert call("step", "aggregate") == 40  # 写者应立即报告占用。
    with c.lock(p, True):  # 换成独占写锁。
        assert call("verify") == 40  # 禁止读到中间状态。
        assert call("step", "aggregate") == 40  # 禁止其他写者。
        assert call("step", "prepare", "--replace") == 40  # 显式替换仍不能抢锁。
        assert act("verify", "--source", start(tmp_path))["files"] == 2  # 不同目录可以独立工作。


# 用途　分开错误类别和监控采样缺失
# 参数　tmp_path 为用例临时目录，monkeypatch 为用后恢复的替身管理器
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 分开错误类别和监控采样缺失 → 断言定位差异
# 例子与预期　用 -k test_error_codes_and_sampling 选例，磁盘耗尽返回 31，观测随后中断仍保留 500 MiB 模拟峰值。
def test_error_codes_and_sampling(tmp_path, monkeypatch):  # 分开错误类别和监控采样缺失。
    assert set(c.CODES) == {0, 1, 2, 10, 11, 12, 20, 21, 30, 31, 32, 40}  # 退出码集合必须恰好十二项。
    for error, code in [  # 逐个比对异常映射。
        (RuntimeError(), 1),  # 普通意外属于内部异常。
        (MemoryError(), 31),  # 内存不足。
        (OSError(errno.ENOSPC, "x"), 31),  # 磁盘容量耗尽也属资源限制。
        (OSError(errno.EIO, "x"), 32),  # 磁盘读写失败单列。
        (c.Error(30, "x"), 30),  # 保留已有业务错误。
    ]:  # 每组检查实际返回。
        assert c.error_code(error) == code  # 映射不允许合并类别。
    with pytest.raises(c.Error) as err:  # 模拟不可能满足的空间需求。
        c.space(tmp_path, 2**100)  # 只查询剩余量，不实际申请巨量空间。
    assert err.value.code == 31  # 核实资源码。
    values = iter(["no device", "12, 500", "unavailable"])  # 安排一次成功读数前后的两次不可用。
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: next(values))  # 隔离设备查询，避免依赖真卡负载。
    probe = c.Progress()  # 建立单独进度实例。
    for _ in range(3):  # 消费三次模拟输入。
        probe._sample()  # 每次更新最近值与峰值。
    assert probe.peaks["vram_MiB"] == 500 and probe.recent["gpu_pct"] is None  # 最后一次不可用也不抹掉已见峰值。


# 用途　拒绝个人文件占位和不可信配置
# 参数　tmp_path 为用例临时目录
# 返回与影响　正常无返回值，违背预期则用例失败
# 上下游　pytest 提供隔离用例 → 拒绝个人文件占位和不可信配置 → 断言定位差异
# 例子与预期　用 -k test_reject_reserved_names_and_conflicting_setup 选例，同名用户内容保留，本机配置禁止覆盖输入身份。
def test_reject_reserved_names_and_conflicting_setup(tmp_path):  # 拒绝个人文件占位和不可信配置。
    p = start(tmp_path)  # 只准备尚未汇总的练习。
    (p / c.JSONL).write_text("user")  # 在明细位置模拟同名个人文本。
    expect(12, "step", "aggregate", "--source", p)  # 已有未登记对象拒绝写入。
    assert (p / c.JSONL).read_text() == "user"  # 内容应完全保留。
    bogus = tmp_path / "bad.json"  # 准备非法本机配置。
    bogus.write_text('{"input_sha256": "other"}')  # 尝试覆盖不能配置的身份字段。
    expect(11, "verify", "--source", p, "--config", bogus)  # 设置边界检查应拒绝。
    expect(  # 再试意外嵌套任务。
        12,  # 目录状态错误。
        "step",  # 选择独立练习入口。
        "prepare",  # 尝试建立新任务。
        "--mode",  # 模式合法。
        "weighted",  # 采用加权示例。
        "--input",  # 原件合法。
        ROOT / "examples/Z.fasta",  # 使用零单位以排除模型干扰。
        "--out-dir",  # 故障只来自输出根。
        p,  # 故意填入已有练习目录。
    )  # 新目录不得建在旧结果内。


@pytest.mark.parametrize("saved, override, chosen", [  # 每行是一组配置设备、命令覆盖与最终设备。
    (None, None, "cuda"),  # 空目录、无参数时选择显卡，不能靠本机恰好有卡蒙混过关。
    ("cpu", None, "cpu"),  # 旧配置明写 CPU 时保持用户选择。
    ("cuda", "cpu", "cpu"),  # 一次性 CPU 参数应盖过配置。
    ("cpu", "cuda", "cuda"),  # 反向覆盖也必须成立。
])  # 四组分别生成独立测试。
def test_device_priority(tmp_path, monkeypatch, saved, override, chosen):  # 直接从入口解析，防止只测字典常量。
    monkeypatch.setattr(c, "CFG", tmp_path)  # 用独立配置目录排除开发者本机设置。
    if saved is not None:  # None 表示根本没有 local.json。
        (tmp_path / "local.json").write_text('{"device":"' + saved + '"}', encoding="utf-8")  # 仅写一个合法设备键。
    argv = ["run", "--input", "x.fa", "--mode", "direct"]  # 这里只解析计划，不打开文件。
    if override is not None:  # 省略参数和显式设置是两种来源。
        argv.extend(["--device", override])  # extend 把选项和值加入原参数列表。
    cfg = c.config(cli.parse(argv))  # 依次应用缺省、配置和命令行。
    assert cfg["device"] == chosen  # 比较实际值，不能把 cuda 改成自动模式。
    assert cfg["config_source"]["overrides"] == (["device"] if override else [])  # 回执须区分主动覆盖。


def test_cuda_missing_stops_encoding(tmp_path, monkeypatch):  # 让没有显卡的机器也能验证拒绝路径。
    from types import SimpleNamespace  # 用具名属性构造只含必要接口的小对象。
    import encode_ntv3 as enc  # 直接测试生产编码入口。
    cuda = SimpleNamespace(is_available=lambda: False)  # 模拟不可见，避免依赖具体硬件。
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))  # 仅本测试替代局部 import。
    monkeypatch.setattr(enc, "verify_encoder", lambda cfg: {})  # 隔离外部模型，不跳过待测设备判断。
    monitor = SimpleNamespace(begin=lambda *args: None)  # 接收进度调用，不产生额外输出。
    with pytest.raises(c.Error, match="--device cpu") as caught:  # 明确要求给出可执行的 CPU 选择。
        enc.save_features(tmp_path, iter(()), 1, {"device": "cuda"}, {}, monitor)  # 模拟已有计划单位的编码请求。
    assert caught.value.code == 11  # 环境错不能伪装成正常完成。
    assert not list(tmp_path.iterdir())  # 不得留下空特征交付。


def test_resume_respects_recorded_device():  # 历史 CPU 计划不受当前新任务默认值影响。
    plan = dict(device="cpu", batch_size=1, max_batch_bases=10112, threads=4, rf_block=512)  # 还原完整资源字段。
    run = dict(plan=plan, definitions=mc.rules(), environment=mc.versions(), elapsed_s=0)  # 固定其余证据。
    mc.resume_plan(run, plan.copy())  # 内容相同即可通过，不要求字典对象相同。
    with pytest.raises(c.Error, match="Plan conflict") as caught:  # 中途改变设备必须显式拒绝。
        mc.resume_plan(run, dict(plan, device="cuda"))  # 生成新字典，保留原计划不变。
    assert caught.value.code == 12  # 冲突属于状态错误，不能触发隐式切换。


# 用途　区分新入口默认参数和旧入口必填项
# 参数　tmp_path 为临时目录，monkeypatch 在本例覆盖配置查找位置
# 返回与影响　缺参数和非法参数退出 2，不产生结果
# 上游 → 下游　命令行解析 → 配置默认值 → 错误检查
# 例子与预期　省略模式时 predict 得到 weighted，旧 run 拒绝。
def test_predict_entry(tmp_path, monkeypatch):  # 只给输入时，新入口与旧运行的必填项不同。
    monkeypatch.setattr(c, "CFG", tmp_path)  # 排除本地设置，测试真正的出厂值。
    args = cli.parse(["predict", "--input", "T6.fasta"], installed=True)  # 不传模式、设备和输出目录。
    assert args.mode == "weighted" and c.config(args)["device"] == "cuda"  # 默认使用分片加权和 CUDA。
    with pytest.raises(SystemExit) as err:  # 旧入口继续要求指定模式。
        cli.parse(["run", "--input", "T6.fasta"])  # 切勿用新默认掩盖旧脚本缺参。
    assert err.value.code == 2  # 参数错误必须单独报告。
    for flags in ([], ["--input", "a", "--batch-size", "0"], ["--input", "a", "--source", "b"]):  # 缺输入、非法批量和混合入口均应拒绝。
        with pytest.raises(SystemExit) as err:  # 参数未通过前不能开始计算。
            cli.parse(["predict", *flags], installed=True)  # 用相同的已安装入口解析。
        assert err.value.code == 2  # 防止不完整参数触发真实运行。


# 用途　验证文件名安全和相同基名的独立位置
# 参数　tmp_path 是本次测试专用输出根
# 返回与影响　创建互不覆盖的工作目录并检查完整编号
# 上游 → 下游　输入文件名 → named_id、allocate → 工作目录
# 例子与预期　两个 Q0 的编号不同。
def test_predict_named_id(tmp_path):  # 检查中文、压缩、长文件名以及两个相同基名。
    suffix = "20261222T000000Z-W-01234567-89ab-4cde-a123-456789abcdef"  # 用完整长度的固定编号验证后缀。
    assert mc.named_id("目录/文件.fa.gz", "weighted", suffix) == "文件_weighted_" + suffix  # 去掉两层后缀，只留文件名。
    name = mc.named_id("中文" * 80 + ".fasta.gz", "direct", suffix)  # 使用多字节字符覆盖边界。
    assert len(name.encode()) <= 255 and name.endswith("_direct_" + suffix)  # 只能缩短前面的可读部分。
    assert "/" not in name and "\ufffd" not in name  # 不夹带目录和半个字符。
    first = mc.allocate(tmp_path, "weighted", False, "Q0.fasta")  # 两次请求的前缀都为 Q0。
    second = mc.allocate(tmp_path, "weighted", False, "Q0.fastq")  # 第二次分配不能抢占第一次工作区。
    assert first != second and first.is_dir() and second.is_dir()  # 两个工作目录可同时存在。


# 用途　验证自选输出根、原计划恢复和命令行覆盖
# 参数　tmp_path 为临时根，monkeypatch 用于本次受控写表故障
# 返回与影响　不使用模型，故障只留工作区，恢复后检查三件结果
# 上游 → 下游　Z → 完整运行 → 写表故障 → resume → 另一模式运行
# 例子与预期　恢复保持 CPU 和原编号，另一次 direct 按显式根交付。
def test_predict_config_and_resume(tmp_path, monkeypatch):  # 无需模型，真实走一次新入口的写表中断和恢复。
    monkeypatch.setattr(c, "CFG", ROOT / "config")  # 保留签收计算定义，只另给私有资源文件。
    custom = tmp_path / "自选结果"  # 使用明确的配置路径，避免写入正式项目。
    config = tmp_path / "local.json"  # 独立的私有文件只在测试目录存在。
    config.write_text(c.compact(dict(run_root=str(custom), device="cpu")), encoding="utf-8")  # 已指定 CPU 时不能自动改用 CUDA。
    base = ["predict", "--input", str(ROOT / "examples/Z.fasta"), "--config", str(config)]  # Z 不加载外部资产。
    options = cli.parse(base, installed=True)  # 新入口省略模式，沿用 weighted。
    original = mc.writer.publish_csv  # 暂存真正的写表接口，恢复时用原实现。
    monkeypatch.setattr(mc.writer, "publish_csv", None)  # 只在测试内注入写表异常。
    with c.Progress() as monitor, pytest.raises(TypeError):  # 让异常正常进入失败保护。
        mc.dispatch(options, c.config(options), monitor)  # 先写准备阶段的可信回执。
    work, = (custom / ".work").iterdir()  # 精确定位唯一一次故障产生的工作目录。
    assert not (custom / work.name).exists() and (work / "failure.json").is_file()  # 未完成不对外交付。
    monkeypatch.setattr(mc.writer, "publish_csv", original)  # 排除故障后再恢复。
    args = cli.parse(["resume", "--source", str(work)])  # 使用旧恢复入口读取新任务计划。
    with c.Progress() as monitor:  # 不提供新的设备或运行根目录。
        result = mc.dispatch(args, c.config(args), monitor)  # 原工作目录决定交付位置。
    target = custom / work.name  # 新布局直接位于自选根下。
    assert Path(result["directory"]) == target and result["files"] == 3  # Z 仅有主表、映射、回执。
    record = mc.load_run(target)  # 复核回执摘要及上下文。
    assert record["plan"]["device"] == "cpu" and record["run_id"] == target.name  # 恢复保留原配置、编号。
    assert record["flow_status"] == "COMPLETE" and not work.exists()  # 交付后不留同名工作目录。
    args = cli.parse(base + ["--out-dir", str(tmp_path), "--mode", "direct"], installed=True)  # 命令行覆盖配置。
    with c.Progress() as monitor:  # 启动另一个独立运行。
        result = mc.dispatch(args, c.config(args), monitor)  # 原先的交付不可改变。
    assert Path(result["directory"]).parent == tmp_path and result["mode"] == "direct"  # 显式根目录和模式生效。
