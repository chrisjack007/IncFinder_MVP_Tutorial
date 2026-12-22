"""Linux CLI. NTv3 defaults to CUDA. Use --device cpu for CPU encoding. RF runs on CPU."""  # 通过帮助页说明正式任务、检查和练习共享这个入口。

import argparse  # 子命令和类型错误交给标准解析器统一处理。
import sys  # 把诊断写到标准错误，给机器保留纯结果流。
from pathlib import Path  # 比较脚本实际位置与用户进入的工程根。

if __package__ == "incfinder_mvp":  # 只有安装入口按包导入，脚本运行时已有脚本目录。
    sys.path.insert(0, str(Path(__file__).resolve().parent))  # 让原有模块优先从这份工程导入。

from common import (  # 以下约定与各业务模块共用，避免入口维护第二套状态表。
    CODES,  # 退出数字还要能查到可读的英文状态。
    F_META,  # 已完成的编码阶段写下设备信息。
    P_META,  # 从预测元数据核对实际进入二级的单位数。
    CSV,  # 主表文件名只从公共定义读取。
    ROOT,  # 当前解释器所安装的工程。
    read_json,  # 使用和核验时相同的 JSON 读取规则。
    STAGES,  # 复算与复查都按五个产物阶段限定范围。
    Progress,  # 在整个动作期间采集进度与资源。
    compact,  # 把成功回执压成单行，便于从最后一行读取。
    config,  # 参数校验后再叠加本地配置与资源默认值。
    error_code,  # 业务异常需要变成调用者可以处理的退出码。
    utc,  # 错误时间统一用 UTC，便于跨主机对照。
)  # 以上工具均不需要先加载编码器或森林。


# 用途　把命令拆成经过约束检查的动作和选项
# 参数　argv 为入口参数序列，installed 区分完整预测命令与原脚本
# 返回与影响　argparse.Namespace，帮助或组合非法时 SystemExit
# 上下游　main 或解析测试 → command 构造子树 → dispatch 使用结果
# 例子与预期　parse(['step','read','--input','x.fa']) 得到 action=step、step=read；此时不访问文件。
def parse(argv=None, *, installed=False):  # 选择日常入口或旧的分步接口，二者共用参数定义。
    parser = argparse.ArgumentParser(  # 关闭缩写，防止拼错的参数被当成其他设置。
        prog="incfinder" if installed else None, description=__doc__, allow_abbrev=False  # 用实际调用方式写帮助标题。
    )  # 两个入口的动作树彼此隔离。
    actions = parser.add_subparsers(dest="action", required=True)  # 必须先选一级动作，选中的名字写到 action。
    fields = dict(  # 以 Python 属性名为索引集中管理帮助文本。
        input="FASTA/FASTQ[.gz] or relocated original",  # 首次运行提供原件，迁移时也用它显式定位。
        mode="length policy",  # 新任务选择整条或分段，不能靠文件扩展名猜。
        source="existing run directory",  # 后续动作从该目录读回执和受管文件。
        out_dir="new run root (default: local run_root)",  # 输出根下面还会分配独立编号。
        config="local settings (default: config/local.json)",  # 此处只登记配置入口，不把本机路径写死。
        device="NTv3: explicit option, config, then cuda. Use --device cpu explicitly. RF uses CPU.",  # 资源优先级稍后由 config 处理。
        batch_size="encoding cap (default: config, then 1)",  # 该上限作用于编码，不等同于森林分块行数。
        from_stage="first stage to recompute",  # 从这里起重新计算，之前的阶段需要核验。
        scope="verification prefix (default: all)",  # 只核查截至指定阶段的依赖。
        export="repeat for more exports",  # 需要多种附加材料时重复传入。
        row_index="preview a zero-based record",  # 从 0 计数，值 1 预览第二条。
        replace="replace this practice stage without prompting",  # 显式同意替换本步并清理失效下游。
    )  # 帮助选项由解析器另行提供。
    choices = dict(  # 把可枚举选项交给解析器拦截拼写错误。
        mode=["direct", "weighted"],  # 两条路径在读取时仍共用格式校验。
        device=["cpu", "cuda"],  # 设备只能选主机或 CUDA。
        from_stage=STAGES,  # read 没有独立产物，不作为复算起点。
        scope=(*STAGES, "all"),  # all 表示核对本次应有的整个结果。
        export=["fragments", "record-results"],  # 回执默认存在，不提供重复导出的选项。
    )  # 后面仅为这五类参数安装 choices。
    parser.set_defaults(**dict.fromkeys(fields))  # 先让所有动作都能读取未传入的字段。
    parser.set_defaults(scope="all", export=[], replace=False, step=None)  # 空导出列表表示不额外保存明细。

    # 用途　按动作安装允许出现的参数
    # 参数　tree 为命令分支，name 为名称，description 为帮助说明，keys 为允许的参数名，required 为必需项
    # 返回与影响　登记选项并返回子解析器，供完整预测入口设置模式默认值
    # 上下游　required 给出必填键；parse → 子解析器 → parse_args
    # 例子与预期　注册 read 后可用 --row-index 1，只给 --replace 会被拒绝。
    def command(tree, name, description, keys, required=()):  # 按动作安装允许出现的参数。
        sub = tree.add_parser(name, description=description, help=description, allow_abbrev=False)  # 将简述同时放入父级和本级帮助。
        for key in keys.split() + ["config"]:  # 每个实际操作都能选择本机配置。
            params = dict(help=fields[key], required=key in required, default=argparse.SUPPRESS)  # 未传的字段不覆盖根解析器已经设好的默认值。
            if key in choices:  # 自由路径无需套用枚举校验。
                params["choices"] = choices[key]  # 从共享选项表提取本参数的合法值。
            if key in ("row_index", "batch_size"):  # 只有两个字段需要先转换为整数。
                params["type"] = int  # 数值范围在解析结束后按用途分开判断。
            if key == "replace":  # 替换是开关，不再消费一个文本值。
                params["action"] = "store_true"  # 出现即表示许可，缺省仍为 False。
            if key == "export":  # 多次请求导出要保留每个值。
                params["action"] = "append"  # 每遇到一次就把材料类型加入列表。
                if name == "prepare":  # 独立准备阶段还没有记录级结果。
                    params["choices"] = ["fragments"]  # 所以此时只能请求检查片段。
            sub.add_argument("--" + key.replace("_", "-"), **params)  # 属性名中的下划线转成用户看到的短横线。
        return sub  # 只给新命令设置自己的默认模式。

    if installed:  # 正式入口只提供完整预测，单步练习仍走原命令。
        fields.update(mode="weighted (default) or direct", out_dir="new root (default: outputs/)")  # 明示两个新默认值。
        sub = command(  # 沿用同一套输入、设备、配置与批量检查。
            actions, "predict", "完整预测，默认 weighted，NTv3 用 CUDA，RF 用 CPU",  # 这里的 predict 包括全部阶段。
            "input mode out_dir device batch_size", ["input"],  # 只有输入不可省略。
        )  # --config 由 command 统一附加。
        sub.set_defaults(mode="weighted")  # 用户明确给出的 direct 仍优先。
        args = parser.parse_args(argv)  # 验证必填项、取值和未知参数。
        if args.batch_size is not None and args.batch_size <= 0:  # 批量必须至少为一。
            parser.error("batch-size must be positive")  # 语法错误返回 2，不创建目录。
        return args  # 不进入旧 run 的必填模式检查。

    command(  # 定义完整运行和主动复算共用的动作。
        actions,  # 注册在一级菜单。
        "run",  # 正常起点为新任务，已有来源时是复算。
        "New --input + --mode, or --source + --from-stage in a new directory",  # 两套必填组合需要在解析后再分辨。
        "input mode source out_dir device batch_size from_stage export",  # 只有 run 可同时涉及输入、资源、起点与正式导出。
    )  # 不在这里硬性要求 input，以便合法复算。
    command(  # 从原进度恢复时不能重选设备。
        actions,  # 与 run 并列，避免隐式覆盖正式结果。
        "resume",  # 从中断处继续并沿用编号。
        "Continue an interrupted .work run without changing the plan",  # 帮助文字强调不改变原计划。
        "source input",  # 允许用原始输入参数纠正迁移后的路径。
        ["source"],  # 需要有工作目录才能找到中断依据。
    )  # 恢复不会替用户新建一次复算。
    command(  # 只读检查有自己的参数范围。
        actions,  # 归入一级动作。
        "verify",  # 用来检查产物与来源的对应关系。
        "Read-only evidence verification, optionally check original bytes",  # 可另行比对原件字节。
        "source scope input",  # 允许缩小到指定阶段。
        ["source"],  # 至少要能定位受检目录。
    )  # 检查不接受替换开关。
    steps = actions.add_parser(  # 为练习单独建立第二层动作。
        "step", help="Run just one practice stage", allow_abbrev=False  # 一次只执行一个步骤，保留精确拼写。
    ).add_subparsers(dest="step", required=True)  # 选中的子步骤保存在 step 属性中。
    command(  # 预览无需先创建准备回执。
        steps, "read", "Preview records without creating a directory", "input row_index", ["input"]  # 可挑一条，也可读至文件末尾。
    )  # 预览不接收输出目录。
    command(  # 首次准备与复用练习目录在同一命令下。
        steps,  # 放在练习菜单中。
        "prepare",  # 生成可供后续步骤读取的映射。
        "Start with --input + --mode or replace with --source + --replace",  # 提醒两个场景各自所需参数。
        "input mode source out_dir replace export",  # 替换时不能用新根目录偷换身份。
    )  # 组合限制留待下面统一核查。
    command(  # 独立编码读取已有准备结果。
        steps,  # 仍是一次练习中的一个阶段。
        "encode",  # 使用编码器生成特征组。
        "Read original again and encode with NTv3",  # 实际序列要回到原文件按计划重读。
        "source input device batch_size replace",  # 允许本次重定位并选择批次上限。
        ["source"],  # 必须找到原有映射。
    )  # 无需再次传入运行模式。
    for key, detail in (  # 最后三步使用相同的参数形状，合并注册逻辑。
        ("predict", "Apply frozen RF"),  # 用特征组驱动森林计算。
        ("aggregate", "Generate trusted JSONL"),  # 分步汇总会保留记录级 JSONL。
        ("write", "Write and reread CSV"),  # 末步需要回读 CSV 核查。
    ):  # 每次迭代分别构建一个独立帮助页。
        command(steps, key, detail, "source replace", ["source"])  # 只从已有目录接续，可显式替换本阶段。
    args = parser.parse_args(argv)  # 取得 Namespace 后再校验跨字段约束。
    if args.batch_size is not None and args.batch_size <= 0:  # 零批量无法推进，负值也没有实际意义。
        parser.error("batch-size must be positive")  # 解析错误走退出码 2，尚未触碰模型。
    if args.row_index is not None and args.row_index < 0:  # 行号允许取 0，不接受负数索引。
        parser.error("row-index must be nonnegative")  # 拒绝 Python 风格的倒序下标。
    if args.action == "run" or args.step == "prepare":  # 只有运行和准备允许在首次与继承两类来源间切换。
        if args.source:  # 已有运行目录就要继承其身份。
            if args.mode:  # 此时再给模式会有两个相互竞争的依据。
                parser.error("mode is inherited")  # 不允许直接把 direct 改为 weighted。
            if args.step and (not args.replace or args.out_dir):  # 复用准备目录需要明确同意覆盖且不允许迁到新根。
                parser.error("prepare --source requires --replace in place")  # 保留上次结果直到替换通过检查。
            if not args.step:  # 没有子步骤说明当前是正式复算。
                if not args.from_stage:  # 来源本身不能说明用户想重算哪一步。
                    parser.error("recompute requires --from-stage")  # 缺少起点时拒绝猜测。
                if args.from_stage not in ("prepare", "encode") and (  # 从预测及更晚阶段开始时已经跳过编码。
                    args.device or args.batch_size or args.input  # 这些资源或原件参数在后段不会生效。
                ):  # 避免接受参数后又静默忽略。
                    parser.error("No input or encoding resource options at this stage")  # 提示选择更早的执行起点。
                if args.from_stage == "write" and args.export:  # 只写表时汇总和准备都已完成。
                    parser.error("write cannot export upstream artifacts")  # 拒绝补导出，防止偷偷重跑上游。
                if args.from_stage != "prepare" and "fragments" in args.export:  # 只有实际执行准备才有机会生成片段。
                    parser.error("Fragment export requires prepare")  # 需要片段时必须从准备开始。
        elif not (args.mode and args.input) or args.from_stage or args.replace:  # 首次运行需要原件和模式，且不能替换或指定复算起点。
            parser.error("Specify --input and --mode for new runs")  # 指出新任务最少的两个参数。
    if args.mode == "direct" and "fragments" in args.export:  # 整条模式没有单独的片段文件。
        parser.error("Fragment export is weighted only")  # 在开始读文件前拒绝无意义的导出。
    return args  # 交出通过语法与组合检查的参数。


# 用途　只在交付后把运行回执转换为用户可读摘要
# 参数　info 为本次成功交付的信息字典
# 返回与影响　读取本次结果目录中的元数据，向终端打印本次主表路径
# 上游 → 下游　dispatch 返回 → show_result → 用户打开 CSV
# 例子与预期　Z 有两条记录和零个计算单位，编码和 RF 均显示未执行。
def show_result(info):  # 只消费本次正式交付的记录，不按时间搜索旧目录。
    folder = Path(info["directory"])  # 交付时返回的实际目录，含本次完整运行编号。
    counts = info["summary"]["records"]  # 统计针对输入记录，不能拿片段数代替。
    units = info["unit_count"]  # 零单位时不会写编码或预测元数据。
    if units:  # 有可计算片段才读取真实设备和门控统计。
        features = read_json(folder / F_META)  # 从已核验的结果读取实际编码设备。
        gates = read_json(folder / P_META)["gate_count"]  # 这里数的是片段，不是全长记录。
        encoding = features["device"].upper()  # cuda 与 cpu 以用户熟悉的大写形式显示。
        second = f"处理 {gates} 个单位" if gates else "未触发"  # 未过门不能声称二级已计算。
        phases = f"NTv3 编码 {encoding}，RF 一级 CPU，RF 二级 {second}（CPU）"  # 分开报告两类硬件。
    else:  # 例如 Z 只留下原始记录和不可评分原因。
        phases = "NTv3 编码、RF 一级和二级均未执行"  # 不虚报使用了设备。
    print(f"交付完成  模式 {info['mode']}  输入 {info['record_count']} 条  计算单位 {units} 个")  # 交付成功不表示每行都能评分。
    print(f"读取与准备完成，{phases}，主表已写入并核验")  # 核验由原有流程在交付前完成。
    print(f"已预测 {counts['predicted']}  跳过 {counts['skipped']}  无法评分 {counts['unscoreable']}  "  # 分开列出正常未评分的两种原因。
          f"失败 {counts['failed']}  不完整 {counts['incomplete']}")  # 不把失败样本计作正常阴性。
    print(f"主表  {folder / CSV}")  # 最后一行只指向刚交付的表。


# 用途　控制成功回执与错误出口
# 参数　argv 为入口参数序列，installed 区分完整预测命令与原脚本
# 返回与影响　本次动作的整型退出码
# 上下游　脚本或测试 → parse、config、dispatch → 终端
# 例子与预期　在项目根以 ['step','read','--input','examples/Q0.fastq'] 调用，验收返回 0。
def main(argv=None, *, installed=False):  # 共享退出码和计算，只选择不同的交互方式。
    args = parse(argv, installed=installed)  # 允许先查看帮助，无须模型或 GPU。
    if installed and Path.cwd().resolve() != ROOT:  # 相对输入、配置和入口必须属于同一个工程。
        print(f"当前环境的 incfinder 关联 {ROOT}，请进入该工程根或切换到本版环境。", file=sys.stderr)  # 拒绝串用另一版模型登记。
        return 11  # 配置或环境错误，不触发计算。
    try:  # 只将实际动作产生的异常映射成应用状态。
        import mode_control  # 延迟导入让帮助页不依赖重型计算库。

        with Progress() as monitor:  # 离开时自动停止采样线程。
            info = mode_control.dispatch(args, config(args), monitor)  # 配置和参数分开传入，调度器按动作读写。
        if installed:  # 原入口依旧输出纯 JSON。
            show_result(info)  # 只有调度器正常返回才会显示主表。
            return 0  # 把成功状态交还终端。
        print(compact(dict(command=args.action, step=args.step, code=0, status=CODES[0], **info)))  # 成功只输出一条 JSON，其中含动作与业务回执。
        return 0  # 本次命令完成，练习目录未必已到最后一步。
    except Exception as exc:  # 保留底层异常供诊断。
        code = 11 if isinstance(exc, ImportError) else error_code(exc)  # 缺依赖归环境错误，其余按公共映射转换。
        if installed:  # 出错时只报告真实阶段与状态，绝不展示旧结果。
            phase = monitor.phase if "monitor" in locals() else "初始化"  # 导入错误发生在创建进度对象以前。
            print(f"未完成  阶段 {phase}  退出码 {code}", file=sys.stderr)  # 错误流与成功摘要分开。
        print(f"{utc()} ERROR {code} {CODES[code]} {exc}", file=sys.stderr)  # 让错误和进度共享诊断流。
        if code == 1:  # 未分类错误才需要完整调用栈。
            import traceback  # 正常路径不加载诊断工具。

            traceback.print_exc()  # 给开发者保留实际出错位置。
        return code  # 让父进程收到与错误提示一致的数字。


# 用途　为当前安装环境提供完整预测入口
# 参数　不收 Python 参数，命令行参数由 parse 读取
# 返回与影响　把执行状态码交还给终端
# 上游 → 下游　已激活环境的 incfinder → main → 原有调度器
# 例子与预期　incfinder predict --input inputs/T6.fasta 默认使用 weighted。
def predict_main():  # 由本环境的 incfinder 命令进入。
    return main(installed=True)  # 保留真实退出码。


if __name__ == "__main__":  # 导入模块做函数测试时不自动运行。
    raise SystemExit(main())  # 将 Python 返回值传给操作系统。
