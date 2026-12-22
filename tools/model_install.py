"""Explicit model maintenance. No model imports, implicit install or credential persistence."""  # 安装与预测分开执行，这里只核查文件、获取材料和登记状态。
import argparse  # 将安装命令解析为可区分的检查、复用与获取请求。
import fcntl  # 用 Linux 文件锁协调对同一模型目录的写入。
import json  # 保留标准版导入，实际回执读写使用 common 的统一接口。
import os  # 查询路径权限、管理句柄并完成同盘改名。
import shutil  # 按文件系统查询可用空间。
import sys  # 设置当前进程的导入路径、诊断输出和退出状态。
import uuid  # 为每次安装和临时文件分配独立编号。
from contextlib import ExitStack, contextmanager  # 用上下文管理器控制一个或多个目录锁的生命周期。
from pathlib import Path  # 把配置中的字符串转为可拼接和检查的路径对象。

sys.dont_write_bytecode = True  # 禁止随后导入的模块生成字节码文件，保持只读检查的边界。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))  # 将本工程 scripts 放在搜索路径最前，优先加载同一版本的公共模块。
import common as c  # 安装与业务入口共用配置、分发定义和登记校验。
import transfer  # 按清单取件、续传和校验单个对象由同目录的传输模块负责。


class InstallerParser(argparse.ArgumentParser):  # 安装器单独约束命令行报错，避免把用户误传的敏感值打印出来。
    # 用途　限制安装器在参数解析失败时回显的内容
    # 参数　self 为当前安装参数解析器，message 为 argparse 生成的错误说明
    # 返回与影响　写入标准错误并退出 2，不进入安装流程
    # 上下游　parse 或 argparse 内部校验 → error → 父类错误处理
    # 例子与预期　误传未支持的选项及其值时，只提示参数有误和帮助入口，不复述这些值。
    def error(self, message):  # 在 argparse 准备回显解析错误时接管提示。
        # 解析器的原始错误可能含误传的凭据，下方先筛掉会回显未知输入的提示。
        if message.startswith("unrecognized arguments") or "ignored explicit argument" in message:  # 未识别的参数和给开关多传的值都可能出现在原始报错中。
            message = "invalid arguments; use --help for supported options"  # 改用不包含原始输入的提示，用户可通过帮助查看合法参数。
        super().error(message)  # 由父类输出用法和提示，沿用语法错误退出码 2。


# 用途　把命令参数解析为明确的检查或安装请求
# 参数　argv 为去掉脚本名的命令行字符串列表
# 返回与影响　返回 Namespace；帮助或参数错误由 argparse 直接退出
# 上下游　main → parse → inspect 或 run
# 例子与预期　parse(['--offline']).offline 为 True，指定来源目录时为字符串，与 --check 同用则退出 2。
def parse(argv):  # 安装选项只在此处解析，不增加业务 CLI 的动作。
    parser = InstallerParser(  # 安装入口统一使用经过错误提示处理的解析器。
        allow_abbrev=False,  # 拒绝把缩写自动解释为某个完整的安装选项。
        description="Verify local NTv3 assets and user-provided code. Only missing RF files can be downloaded.",  # 帮助中说明 NTv3 和配套源码须预备好，自动取件限缺失的 RF。
        epilog="For an interrupted install, rerun the exact command. Never change local.json.",  # 提示中断后保留原选项重试，工具不代写本机配置。
    )  # 此时帮助信息已就绪，接下来声明允许的选项。
    parser.add_argument("--config", metavar="FILE", help="whole configuration (default: local.json or project)")  # 选择整份本地配置，未指定时按公共读取规则寻找默认值。
    modes = parser.add_mutually_exclusive_group()  # 纯检查和离线登记会产生不同副作用，禁止混用。
    modes.add_argument("--offline", nargs="?", const=True, metavar="DIR",  # 不给选项为 None，只给选项为 True，提供 DIR 时得到路径字符串。
                       help="never connect; register existing files or import from read-only DIR")  # 两类离线请求都不能在失败后改走网络。
    modes.add_argument("--check", action="store_true",  # 只读开关默认为 False，显式提供后才进入检查。
                       help="read-only readiness: 0 ready, 1 not ready, 2 invalid arguments")  # 将已就绪、未就绪或检查失败、语法错误分别对应到 0、1、2。
    args = parser.parse_args(argv)  # 先拒绝错误组合和未知参数，避免产生安装副作用。
    for flag, value in (("--config", args.config), ("--offline", args.offline)):  # 对两个可含路径值的选项逐个检查。
        if (isinstance(value, str) and (not value.strip() or "://" in value or "?" in value or "#" in value)) or sum(  # 拒绝空白、网址和疑似查询或片段参数，避免把远程地址误作本地路径。
                a.split("=", 1)[0] == flag for a in argv) > 1:  # 同时识别分开传值和等号传值，防止后一个路径覆盖前一个。
            parser.error("provide " + flag + " once with a valid path")  # 只指出出错的选项名，提示重新给出唯一有效路径。
    return args  # 保留三态离线请求供后续判断。


# 用途　读取稳定文件的实测大小与 SHA-256
# 参数　path 为待核文件的 Path，允许尚未存在
# 返回与影响　返回字节数和摘要二元组，缺失返回两个 None，异常对象终止核验
# 上下游　matches、combine 或 begin_work → observed → 完整性判断
# 例子与预期　长度为 0 的普通文件返回 0 和空内容的摘要；目录会被拒绝。
def observed(path):  # 将未找到、文件不安全和内容不符分开判断。
    if not os.path.lexists(path):  # lexists 可看见失效链接，避免把它当作可新建路径。
        return None, None  # 尚未获取的文件没有实测长度和摘要。
    c.setup(not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1,  # 拒绝符号链接、非普通文件和多硬链接文件。
            "Expected an unlinked regular file")  # 不沿异常路径读取未知内容。
    before = path.stat()  # 记录哈希计算前的文件状态。
    digest = c.sha(path)  # 按实际字节计算摘要，不能靠文件名和大小判定合格。
    after = path.stat()  # 再取一次文件状态以发现读取期间的变化。
    c.setup((before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)  # 比较节点号、大小、内容修改时间和状态变化时间。
            == (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns),  # 前后四项相同才接受本次观测。
            "File changed during inspection")  # 检查过程中发生变化时不把两次状态拼成一条结果。
    return after.st_size, digest  # 返回实测长度和 SHA-256 字符串，供清单逐项比对。


# 用途　按清单判断文件是否可用，并可选地填写观测值
# 参数　path 为目标文件路径，spec 含 size_bytes 和 sha256，report 为可选的可变条目字典
# 返回与影响　返回布尔值；给出 report 时更新实测大小、摘要及状态
# 上下游　scan、stage 或 commit 等 → matches → 复用、取件或拒绝
# 例子与预期　某文件长度正确但改动一个字节时返回 False，report 中 status 为 invalid。
def matches(path, spec, report=None):  # 所有单件复核共用相同的完整性标准。
    size, checksum = observed(path)  # 取得实测值，文件缺失时两项都是 None。
    ok = (size, checksum) == (spec["size_bytes"], spec["sha256"])  # 大小和摘要须同时相同。
    if report is not None:  # 部分调用只需要判断结果，不需要留下本步记录。
        report.update(actual_bytes=size, actual_sha256=checksum,  # 把现场值写回原条目，不改预期大小和摘要。
                      status="verified" if ok else "missing" if size is None else "invalid")  # 找不到记 missing，存在但不符记 invalid，二者的处置不同。
    return ok  # 上层依据真假决定是否继续。


# 用途　为 RF 整件或分卷构造固定发行地址
# 参数　source 为包含平台、获取途径、仓库及标签的来源字典，name 为附件文件名
# 返回与影响　返回 HTTPS 地址字符串，不发网络请求
# 上下游　download → url_for → transfer.fetch
# 例子与预期　给出 GitHub 的 v0.5.0rc2 和 stage1.joblib，地址以 /releases/download/v0.5.0rc2/stage1.joblib 结尾。
def url_for(source, name):  # 地址只由核过的来源与文件名组成。
    # 自动获取仅限 RF，四份配套源码不发起元数据或文件请求。
    c.setup(source["kind"] == "github" and source["acquisition"] == "official_download"  # 允许构造地址的来源须同时满足 GitHub 平台与官方取件方式。
            and source["repository"] == "chrisjack007/IncFinder_showcase"  # 限定两阶段 RF 原发行仓库，防止将同名附件引向其他项目。
            and source["tag"] == "v0.5.0rc2", "Unsupported automatic download")  # 锁定模型版次，不根据默认分支或最新版本动态选择。
    return f"https://github.com/{source['repository']}/releases/download/{source['tag']}/{name}"  # 将已核定的发行标签与整件或分卷文件名组合成附件地址。


# 用途　把清单相对路径映射到本机实际文件
# 参数　dirs 为三组目录到实际 Path 的映射，row 为含 path 的文件条目
# 返回与影响　返回对应目标 Path，不修改目录
# 上下游　scan、budget、stage、commit → target → 文件核查或落盘
# 例子与预期　若 models/rf 映射到 /data/rf，则 models/rf/stage1.joblib 定位为 /data/rf/stage1.joblib。
def target(dirs, row):  # 外置部署只改变父目录，保留固定文件名。
    path = Path(row["path"])  # 拆分清单给出的目录标识和基本文件名。
    return dirs[str(path.parent)] / path.name  # 从本次配置查找真实父目录，再接上原始文件名。


# 用途　为阈值或一件外部资产建立回执条目
# 参数　row 为清单中含路径、预期大小和摘要的字典
# 返回与影响　返回新的待查字典，尚未观测实际文件
# 上下游　describe → info → scan 和提交前复核
# 例子与预期　info(阈值条目) 的 source_id 默认为 project，status 为 unchecked。
def info(row):  # 先保留预期身份，再填充核验结果。
    return dict(path=row["path"], source_id=row.get("source_id", "project"),  # 清单未指定远端来源的阈值按工程内文件登记。
                size_bytes=row["size_bytes"], sha256=row["sha256"], action="skipped",  # 预期大小与哈希来自清单，初始动作表示还未处理。
                actual_bytes=None, actual_sha256=None, status="unchecked")  # 明确区分未核查、已核查缺失和已核查不符。


# 用途　准备本次配置、分发定义和基础核验记录
# 参数　args 为解析结果，record 为回执或只读报告字典，inspection 为仅限关键字传入的诊断开关
# 返回与影响　返回目录映射和内存计划，原地补齐 record，阈值不符立即失败
# 上下游　inspect 或 install → describe → 目录与资产检查
# 例子与预期　采用完整定义时 items 共 14 项，第 0 项为项目阈值，后续依次为 NTv3 的 7 个文件、4 个源码文件和 2 个 RF 权重。
def describe(args, record, *, inspection=False):  # 共用定义解析路径，仅纯检查允许保留依赖不匹配信息继续诊断。
    cfg = c.config(args)  # 从显式文件、本地文件或缺省设置选择配置。
    dirs = c.model_dirs(cfg)  # 验证nt_dir、vendor_dir、rf_dir 这三个键的完整性并统一解析路径。
    record.update(config_sha256=cfg["config_source"]["sha256"],  # 配置变动可通过文件内容摘要追踪。
                  config_file=cfg["config_source"]["file"],  # 记录实际选中的配置文件，未用文件时保留空值。
                  location={k: str(v) for k, v in dirs.items()},  # 使用字符串记录目标目录，便于 JSON 回读。
                  deployment=c.deployment(dirs),  # 区分完全位于工程内与含外部路径的部署。
                  layout_id=c.layout_id(dirs))  # 为本机、用户及本工程的目录布局生成标识，防止误用其他现场的登记。
    plan, threshold = c.delivery(inspection=inspection)  # 按路径组装内存计划并分出工程内阈值，纯检查还要报告依赖差异。
    record.update(software_version=plan["software_compat"]["release"],  # 记录内存计划依据计算定义确定的软件版本。
                  model_version=plan["model_version"], delivery_sha256=c.DELIVERY,  # 分开记录模型版本和整份分发文件的身份。
                  assets_sha256=plan["assets_sha256"], contract_sha256=plan["contract_sha256"],  # 资产清单与计算定义分别核验，互不替代。
                  compatibility=plan["software_compat"], licence={"sources": plan["sources"]})  # 分别保存兼容性报告和三类来源的客观依据，回执不记录个人确认。
    record["items"] = [info(threshold)] + [info(row) for row in plan["files"]]  # 先放工程阈值，再按 7 件 NTv3、4 件配套源码、2 件 RF 排列，卷号不占用资产行。
    local = record["items"][0]  # 索引 0 固定对应工程内的阈值文件。
    local["action"] = "reused"  # 阈值只从当前工程读取，不从外部模型目录补齐。
    c.setup(matches(c.safe_path(c.ROOT / threshold["path"]), threshold, local),  # 检查安全路径及阈值实物，现场结果写回第 0 项。
            "Project thresholds failed verification")  # 阈值改变时在安装前停止，防止运行判定标准漂移。
    return dirs, plan  # 返回目标目录与内存计划，调用方还要检查 NTv3 的 7 个模型及配套文件、4 个配套源码文件和 2 个 RF 权重。


# 用途　盘点NTv3 模型、配套源码与 RF 的存放目录并分离合格与不合格项
# 参数　plan 为按路径组装的内存计划，dirs 为实际目录，items 为回执条目列表，pending 指是否容许目录中有事务标记
# 返回与影响　更新实测值，返回缺失或不匹配的清单和回执条目配对列表
# 上下游　inspect、install → scan → 缺口报告或安装预检
# 例子与预期　NTv3 的 7 个模型及配套文件、4 个配套源码文件和 2 个 RF 权重中只有 stage2.joblib 不存在时，返回一对条目且其状态为 missing。
def scan(plan, dirs, items, *, pending=False):  # 先检查目录边界，再核各文件。
    for key, folder in dirs.items():  # 依次检查每个逻辑目录及其实际位置。
        names = {r["source_path"] for r in plan["files"] if str(Path(r["path"]).parent) == key}  # 按资产路径的父目录筛出本组文件名，目录中的未知对象不能冒充所需材料。
        c.validate_directory(folder, names, pending=pending)  # 未知对象、异常链接或不允许的标记都会中止。
    missing = []  # 待处理列表起初为空。
    for row, entry in zip(plan["files"], items[1:], strict=True):  # 跳过已核的阈值，严格对齐 NTv3 的 7 个模型及配套文件、4 个配套源码文件和 2 个 RF 权重和相应回执条目。
        if matches(target(dirs, row), row, entry):  # 按配置映射到磁盘，并把实测状态写进 entry。
            entry["action"] = "reused"  # 合格原件保留，后续无须重复获取。
        else:  # 未命中可能是缺件，也可能是已有文件损坏。
            missing.append((row, entry))  # 保留定义与实际状态的关联，让上层决定能否补齐。
    return missing  # 返回缺口清单，安装时还要排除禁止覆盖的 invalid。


# 用途　分别诊断完整性、兼容性、本工程登记和技术就绪状态
# 参数　args 为含配置选择的 --check 参数对象
# 返回与影响　就绪返回 0，未就绪返回 1，异常交给 main，不联网、不写入、不启用
# 上下游　main → inspect → 终端和退出状态
# 例子与预期　NTv3 的 7 个模型及配套文件、4 个配套源码文件和 2 个 RF 权重和阈值完整且环境兼容，若没有本工程有效回执，则显示 unregistered 和 not_ready，返回 1。
def inspect(args):  # 该分支不进入登记流程。
    report = {}  # 仅在内存中保留这次只读检查的条目。
    integrity = compatibility = registration = "unknown"  # 未完成核验的维度保留 unknown，防止把缺少依据误报为已通过。
    ready = False  # 先将技术就绪设为否，只有各项核查完成后才能改变。
    try:  # 即使发现异常也要在 finally 中输出已查明的状态。
        dirs, plan = describe(args, report, inspection=True)  # 只在内存组装配置和检查报告，不申请安装编号。
        mismatched = report["compatibility"]["mismatched"]  # 读取实际依赖与计算要求之间的差异列表。
        compatibility = "incompatible" if mismatched else "compatible"  # 差异为空才报告兼容，文件是否完整仍单独检查。
        if mismatched:  # 有不匹配项时向用户指出具体依赖。
            print("Missing or incompatible dependencies:", ", ".join(mismatched))  # 列出缺失或版本不合的项目，方便修复环境后复查。
        for key, source in plan["sources"].items():  # 遍历三个来源的客观获取定义，无需联系上游。
            print(key, "acquisition=" + source["acquisition"], "access=not_attempted")  # 区分计划中的获取途径与本次访问状态，检查始终未尝试联网。
        gaps = scan(plan, dirs, report["items"], pending=True)  # 先允许目录内存在事务标记以盘点文件，稍后再核标记的提交依据。
        integrity = "incomplete" if gaps else "complete"  # 缺失或摘要不符都会造成缺口，完整性与是否登记分开报告。
        for item in report["items"]:  # 逐条显示阈值和外部文件的观测值。
            print(item["status"], item["path"], item["actual_bytes"], item["actual_sha256"])  # 输出清单路径、状态、实际长度和摘要供复查。
        if mismatched:  # 即使所有文件都完整，依赖冲突仍阻止就绪。
            return 1  # 提前返回 1，仍由 finally 输出各项已知状态。
        registration = "unregistered"  # 未查到适用于当前布局的有效回执前按未登记处理。
        c.check_markers(dirs)  # 核对遗留事务标记对应的成功记录，纯检查不清场。
        if c.registered(dirs):  # 查找本工程可复核的技术登记，旧格式或其他工程的回执不能代用。
            registration = "registered"  # 仅在回执有效时把登记状态改为已登记。
            ready = not gaps  # 登记有效且本次没有文件缺口，才能报告就绪。
    finally:  # 正常返回、提前退出和异常都要显示独立诊断项。
        if "compatibility" in report and compatibility == "unknown":  # 若前置核验中断，检查内存中是否已经得到了兼容性依据。
            compatibility = "incompatible" if report["compatibility"]["mismatched"] else "compatible"  # 保留已得到的环境结论，例如依赖兼容但工程阈值损坏。
            integrity = "incomplete"  # 此时完整的资产核验未通过，不可把部分结果报成完整。
        print("integrity=" + integrity, "compatibility=" + compatibility,  # 同行列出文件和兼容性，供用户区分缺件与依赖不匹配。
              "registration=" + registration, "readiness=" + ("ready" if ready else "not_ready"))  # 同时显示登记与就绪状态，完整兼容仍可能未登记。
    return 0 if ready else 1  # 已就绪退出 0，其他正常完成的检查退出 1，解析错误由外层处理。


# 用途　在指定目录持有非阻塞独占锁
# 参数　folder 为已存在的工程根或资产目录 Path
# 返回与影响　返回上下文管理器，占用时立即报错，离开 with 时关闭描述符
# 上下游　run 或 install → exclusive → 受保护的核验与修改
# 例子与预期　同一目录已有排他锁时，另一次独立打开并请求该锁会收到 BlockingIOError。
@contextmanager  # 用 with 或 ExitStack 确定独占期。
def exclusive(folder):  # 直接锁目录，不向模型目录附加普通锁文件。
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)  # 打开实际目录，拒绝末级路径为符号链接。
    try:  # 取得句柄后，无论加锁或后续操作是否成功都要释放。
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # 要求互斥访问且不排队，目录正在使用时立即返回错误。
        yield  # 只有持锁成功才进入调用方的操作区间。
    finally:  # 出错和正常退出共用释放路径。
        os.close(fd)  # 随目录句柄关闭释放本次持有的锁。


# 用途　通过临时文件提交完整 JSON 记录
# 参数　path 为未占用的最终回执或标记路径，obj 为待序列化字典
# 返回与影响　在同一文件系统内先写后改名，目标已存在时报错
# 上下游　save_receipt 或 commit → atomic_record → 完整回执或待提交标记
# 例子与预期　有写权限时第一次写新编号成功；用同一路径再写将被拒绝。
def atomic_record(path, obj):  # 由上层持锁，避免安装尝试之间相互覆盖。
    """Never expose incomplete JSON as a finished receipt."""  # 写入中的中间结果不能当作有效登记读取。
    c.safe_path(path, private=True)  # 检查路径组成，允许受控的内部工作目录。
    c.setup(not os.path.lexists(path), "Record already exists")  # 已有文件或失效链接都表示目标名称已占用。
    parent = path.parent / c.CACHE / obj["key"] if path.name == c.PENDING else path.parent  # 待提交标记的临时文件留在对应缓存内，其余记录在目标同目录暂存。
    temp = c.safe_path(parent / ("." + uuid.uuid4().hex + ".tmp"), private=True)  # 随机临时名降低多次尝试碰撞的可能。
    c.write_json(temp, obj)  # 使用工程统一的 JSON 写入规则。
    os.rename(temp, path)  # 完成写入后再把记录放到读者约定的位置。


# 用途　按磁盘估算待补文件与分卷所需的空间
# 参数　missing 为缺件配对列表，dirs 为目标目录映射，cache_key 为请求摘要，online 表示是否允许联网
# 返回与影响　返回设备号字符串映射到所需及可用字节的字典，路径不可写会报错
# 上下游　install → budget → 可用空间预检
# 例子与预期　若仅缺一件 100 字节的整件且无缓存，该盘所需量增加 100；文件已齐则返回空字典。
def budget(missing, dirs, cache_key, online):  # 在开始写入和传输前确认各存储位置的余量。
    # 用途　判定缓存是否已具备一个完整对象
    # 参数　path 为缓存中的文件路径，spec 含目标大小和摘要，online 由外层传入
    # 返回与影响　返回布尔值，不完整前缀仍按整件估算
    # 上下游　budget → complete → 决定需新增的空间
    # 例子与预期　正式缓存缺失但 .part 已完整且摘要正确时，在线模式返回 True，离线模式返回 False。
    def complete(path, spec):  # 估算时考虑上次取件完成却没来得及改名的情况。
        return matches(path, spec) or (online and matches(path.with_name(path.name + ".part"), spec))  # 优先核实完整缓存，只有在线获取还可直接接续完整的下载残件。

    volumes = {}  # 同一设备上的多个目录共用一份可用空间。
    for row, entry in missing:  # 对每个目标缺件分别统计，entry 在此处不修改。
        folder = target(dirs, row).parent  # 找到准备存放文件的实际目录。
        existing = next(d for d in [folder, *folder.parents] if d.exists())  # 目录尚未创建时向上寻找最近的现有位置。
        c.setup(existing.is_dir() and os.access(existing, os.W_OK | os.X_OK),  # 创建子目录需要在父目录具有写入和遍历权限。
                "Model destination is not writable")  # 无法落盘时不开始取件。
        volume = volumes.setdefault(str(existing.stat().st_dev), {  # 以设备号分组，已有条目的累计值须保留。
            "required_bytes": 0, "available_bytes": shutil.disk_usage(existing).free,  # 初次遇到该盘时从零累计，并读取剩余字节数。
        })  # 后续同盘项目继续使用同一份统计字典。
        cache = c.safe_path(folder / c.CACHE / cache_key, private=True)  # 只考虑与本次请求一致的受控缓存。
        if complete(cache / row["source_path"], row):  # 最终文件若已完整，就不再分配重复的空间。
            continue  # 也不再统计这个完整对象的各个分卷。
        volume["required_bytes"] += row["size_bytes"]  # 预留最终文件大小，包括 RF 合并后的整件。
        if online:  # 离线来源提供完整文件，只有联网获取才涉及分卷。
            for part in row.get("parts", ()):  # 整件无分卷列表时此循环为空。
                if not complete(cache / part["name"], part):  # 对每个附件再核查缓存与可直接完成的残件。
                    volume["required_bytes"] += part["size_bytes"]  # 合并前分卷与整件会同时存在，二者的空间要相加。
    return volumes  # 交给 install 逐盘比较需求量和可用量。


# 用途　顺序拼接本地分卷或复制单件到受控缓存
# 参数　files 为有序输入路径，dest 为缓存目标，spec 为最终文件定义，metrics 可选用于统计导入字节
# 返回与影响　校验后替换缓存文件；失败不直接覆盖已在用模型
# 上下游　download 或 stage → combine → 缓存核验
# 例子与预期　两个分卷分别含 ab 与 cd 时生成 abcd，顺序颠倒会导致最终摘要不符。
def combine(files, dest, spec, metrics=None):  # 离线单件与在线多卷共用一条写入和复核路径。
    """Stream verified local inputs into a private file, never directly into an active path."""  # 数据先写到缓存内的临时文件。
    tmp = dest.with_name(dest.name + ".incomplete")  # 给未完成的文件单独命名，避免误作合格材料。
    if os.path.lexists(tmp):  # 上次合并中断时可能留下临时对象。
        observed(tmp)  # 清理前确认它是属于该路径的普通文件并核查状态。
        tmp.unlink()  # 去掉这个未完成的输出，重新按序合并。
    with tmp.open("xb") as out:  # 排他新建二进制输出，防止覆盖随后出现的同名对象。
        for path in files:  # 严格按上层传入的顺序处理各输入。
            with path.open("rb") as src:  # 来源文件全程只读。
                while block := src.read(2**20):  # 每次最多取 1 MiB，控制大权重合并时的内存。
                    out.write(block)  # 不解码也不加分隔符，保持分卷的原始字节。
                    if metrics is not None:  # 离线导入会传入统计对象，内部拼卷不计入导入量。
                        metrics["copied_bytes"] += len(block)  # 按实际写入块的长度累计本次复制量。
        out.flush()  # 将 Python 缓冲内容交给操作系统。
        os.fsync(out.fileno())  # 请求系统把文件数据同步到存储设备。
    c.setup(matches(tmp, spec), "Imported or assembled file failed verification")  # 按整件定义校验长度和内容，不能仅依赖分卷各自正确。
    os.replace(tmp, dest)  # 仅通过复核后才替换最终缓存路径。


# 用途　补齐缺失的 RF 整件，或下载并合并有序分卷
# 参数　source 为 RF 发行来源，row 为组装计划，dest 为缓存路径，item 为目标条目，stats 为本次访问和流量记录
# 返回与影响　更新获取动作、分卷状态和流量，结果停留在缓存
# 上下游　stage → download → transfer.fetch 或 combine
# 例子与预期　按正式清单，stage1.joblib 走整件，stage2.joblib 按 22 卷逐件复核后再验整件。
def download(source, row, dest, item, stats):  # 分发附件的数量与运行时文件数分别处理。
    c.setup(row["source_id"] == "rf", "Only RF may be downloaded by this installer")  # 在线分支仅接受 RF，用户自备的权重与配套源码不能进入下载流程。
    before = stats["network_bytes"]  # 保存本次取件前的累计网络字节数，以识别上次留下的完整残件。
    if row["assembly"] == "single":  # 按分发定义决定是否需要组装。
        transfer.fetch(url_for(source, row["source_path"]), dest, row, stats)  # 将固定发行版的整件地址传给传输层，由它核验文件长度和摘要。
        if stats["network_bytes"] == before:  # 本条处理前后字节数不变，说明无需接收新的网络数据。
            item.update(action="reused", from_cache=True)  # 标记缓存复用，避免把已完整的残件记为重新下载。
        else:  # 只有实际新增网络字节才记入下载动作。
            item["action"] = "downloaded"  # 记录本条走整件获取流程，实际网络字节另计。
        return  # 整件无须再进入分卷汇合流程。
    item["action"] = "merged"  # 标注结果来自分卷合并。
    item["parts"] = []  # 为回执准备逐卷观测列表。
    parts = []  # 单独保存按清单顺序排列的缓存路径。
    for part in row["parts"]:  # 按清单中的固定次序访问每一卷。
        path = dest.with_name(part["name"])  # 每卷独立存放在最终缓存文件的同级位置。
        parts.append(path)  # 后续合并沿用这一顺序，不重新按文件名猜测排序。
        detail = dict(part, received_bytes=0, actual_sha256=None, status="unchecked")  # 复制分卷预期值，再补上初始实测字段。
        item["parts"].append(detail)  # 后续会就地更新这个字典，失败时也能看到已尝试的分卷。
        try:  # 确保传输成功或异常都留下检查结果。
            if not matches(path, part):  # 完整命中已核缓存时跳过网络请求。
                transfer.fetch(url_for(source, path.name), path, part, stats)  # 缺卷或已有卷内容不符时，请求该卷并核对它自己的摘要。
        finally:  # 传输出错也要记录实际完成的内容。
            matches(path, part, detail)  # 按正式卷名检查缓存是否已经完整。
            prefix = path.with_name(path.name + ".part")  # 查找传输层尚未提升为成品的残件。
            detail["received_bytes"] = (detail["actual_bytes"] or  # 优先填入正式缓存文件已观测的非零长度。
                                        (prefix.stat().st_size if prefix.is_file()  # 否则若有普通残件，记录断点已有的字节数。
                                         and not prefix.is_symlink() else 0))  # 不把符号链接指向的内容算作本卷进度。
        c.setup(detail["status"] == "verified", "Invalid RF part")  # 任何一卷未通过都不能开始合并。
    combine(parts, dest, row)  # 所有分卷通过后再按最终权重定义检查整件。


# 用途　为每个缺件选取合格缓存、离线导入或在线获取
# 参数　missing 为缺件与回执配对，plan 为分发定义，dirs 为目标映射，origin 为离线根或 None，key 为请求摘要，record 为安装记录
# 返回与影响　生成并核验缓存内容，更新每件动作和失败时正在处理的路径
# 上下游　install → stage → commit
# 例子与预期　缺两件且一件命中缓存、另一件来自离线目录时，动作分别为 reused 和 imported，网络字节不增加。
def stage(missing, plan, dirs, origin, key, record):  # 这一步只准备材料，未完成整组登记。
    sources = plan["sources"]  # 直接使用以 ntv3、vendor 和 rf 为键的来源字典。
    for row, item in missing:  # 每个缺件同时有清单定义和待填回执条目。
        record["current_item"] = row["path"]  # 若途中失败，错误可精确定位到当前对象。
        folder = target(dirs, row).parent  # 用文件最终位置选择同盘缓存。
        cache = c.safe_path(folder / c.CACHE / key, private=True)  # 请求摘要不同的材料使用不同子目录。
        cache.mkdir(parents=True, exist_ok=True)  # 重试时允许已存在的缓存目录继续使用。
        dest = cache / row["source_path"]  # 缓存文件名与分发定义保持一致。
        if matches(dest, row):  # 命中已有完整材料时仍先核对大小和摘要。
            item["action"] = "reused"  # 缓存复用不增加获取量。
            item["from_cache"] = True  # 将缓存复用与目标目录中原有文件区分开。
        elif origin:  # 有明确离线来源时仅从该来源取件。
            item["action"] = "imported"  # 在回执中注明本件来自本地导入。
            combine([origin / row["path"]], dest, row, record)  # 传入单件路径，复制期间记录字节量并在结束后校验。
        else:  # 裸离线模式的缺件已在预检时拒绝，能到这里的缺件按在线流程获取。
            download(sources[row["source_id"]], row, dest, item, record)  # 按来源编号读取正确的仓库与固定版本。
        c.setup(matches(dest, row, item), "Invalid staged file")  # 缓存落盘后再按最终资产身份核实，失败时保留当前路径。
    record.pop("current_item", None)  # 只有本件完全合格才清空当前处理位置。


# 用途　检查指定的离线来源是否能完整提供本版所需文件
# 参数　source_dir 为本地来源路径字符串或 None，dirs 为目标目录映射，plan 为分发定义，missing 为目标缺件列表
# 返回与影响　返回安全的来源根路径或 None，拒绝缺损、越界或部分重叠的来源
# 上下游　install → source_tree → stage
# 例子与预期　目标已经齐全但另给的 DIR 少了 vocab.json，依然在预检阶段拒绝；来源与目标完全同址且合格时不复制。
def source_tree(source_dir, dirs, plan, missing):  # 指定来源时不能仅验证即将复制的子集。
    if source_dir is None:  # 未给来源与只写 --offline 均无独立来源目录。
        return None  # 后面的逻辑由请求策略与目标缺口决定。
    origin = c.safe_path(Path(source_dir))  # 复核路径组成并转换为可比较的绝对路径。
    c.setup(origin.is_dir() and os.access(origin, os.R_OK | os.X_OK), "Offline source unavailable")  # 根目录须存在、可读取且可遍历。
    if all(origin / key == folder for key, folder in dirs.items()):  # 比较三组实际路径，以区分完全同址与异址导入。
        # 前面已逐项核过目标，同一目录不能复制回自身。
        c.setup(not missing, "Incomplete in-place offline assets")  # 同址时复用已完成的目标检查，不能有任何缺口。
        return origin  # 返回根目录供记录对应，同址没有待复制项。
    for folder in (*dirs.values(), c.ROOT / ".install"):  # 逐一检查三组目标及本工程安装记录目录。
        c.setup(origin != folder and origin not in folder.parents and folder not in origin.parents,  # 异址来源与上述目录不能相同，也不能互为上下级。
                "Offline source must be independent of destination and receipts")  # 防止写入目标或回执时意外改变只读来源。
    # 即使所有目标文件都合格，异址来源也必须独立包含全部 NTv3 的 7 个模型及配套文件、4 个配套源码文件和 2 个 RF 权重。
    for key in dirs:  # 外部完整来源必须具备三组材料。
        source = c.safe_path(origin / key)  # 依次拼出模型、配套代码及 RF 的标准子目录并检查路径。
        c.setup(source.is_dir() and os.access(source, os.R_OK | os.X_OK),  # 单独确认每一组的读取与遍历权限。
                "Missing or unreadable offline directory: " + key  # 定位离线根中缺失或不可读的逻辑子目录。
                + (" at " + c.VENDOR_REVISION if key == "vendor/ntv3" else ""))  # 遇到配套源码目录缺失时附上官方获取修订 C，便于用户定位原件。
        c.validate_directory(source, {r["source_path"] for r in plan["files"]  # 按内存计划限定目录允许的文件名，拒绝无关内容混入。
                                      if str(Path(r["path"]).parent) == key})  # 按逻辑父目录分组，防止把其他组文件混入。
    for row in plan["files"]:  # 即使目标没有缺件，异址来源的 NTv3 的 7 个模型及配套文件、4 个配套源码文件和 2 个 RF 权重也要逐一验。
        revision = " at " + c.VENDOR_REVISION if row["source_id"] == "vendor" else ""  # 单件错误也要为配套源码注明修订 C，与历史计算修订 B 区分。
        c.setup(matches(c.safe_path(origin / row["path"]), row),  # 将来源文件和清单中的大小、摘要同时比对。
                "Offline source missing or invalid: " + row["path"] + revision)  # 报告相对路径及适用的源码修订，离线失败不会转为自动联网。
    return origin  # 完整通过后才把来源交给后续按需复制。


# 用途　统一填写尝试的结束状态
# 参数　record 为本次记录，status 为 success、failed 或 partial
# 返回与影响　原地设置结果、结束 UTC 与启用标志，不负责写文件
# 上下游　commit 或 run → set_result → save_receipt
# 例子与预期　set_result(record,'partial') 将 activated 设为 False，并保留已确认的单件信息。
def set_result(record, status):  # 把状态和值的对应规则集中在一处。
    record.update(status=status, ended_at=c.utc(), activated=(status == "success"))  # 内存中的成功还须通过登记校验并完成回执写入。


# 用途　将一次尝试的结果保存到当前工程
# 参数　record 为含唯一 install_id 的完整记录
# 返回与影响　创建本地 JSON 回执，不写入共享模型目录
# 上下游　commit 或 run → save_receipt → atomic_record
# 例子与预期　尝试编号为 X 时，回执相对路径为 .install/receipts/X.json。
def save_receipt(record):  # 不同工程即使使用同一组模型也各自保存证据。
    path = c.ROOT / ".install" / "receipts" / (record["install_id"] + ".json")  # 从本工程根目录和本次编号确定唯一位置。
    atomic_record(path, record)  # 先完整写出，再以最终名称出现。


# 用途　为同一请求保留可核查的重试关系
# 参数　record 为已确定 request_sha256 和 install_id 的本次记录
# 返回与影响　返回请求摘要，更新工作日志；必要时填入 resumed_from
# 上下游　install 预检 → begin_work → 缓存复用与本次回执
# 例子与预期　相同请求上次为 partial 时新编号指向上次编号；上次已成功时不填续装关系。
def begin_work(record):  # 初次安装与重试都分配独立尝试编号。
    """Only an earlier attempt of this exact project, plan and acquisition policy may resume."""  # 只有工程、布局、定义、配置和获取策略一致时才沿用同一个工作日志。
    key = record["request_sha256"]  # 按已核实的请求摘要选择恢复记录。
    path = c.safe_path(c.ROOT / ".install" / "work" / (key + ".json"), private=True)  # 工作日志位于当前工程，与历史回执分开。
    if path.exists():  # 仅在存在先前尝试时判断是否续接。
        observed(path)  # 先确认日志是稳定、无多重链接的普通文件。
        previous = c.read_json(path, unique_keys=True)  # 拒绝日志中的重复键，防止后一个编号掩盖前一个值。
        previous_id = previous["install_id"]  # 上次编号稍后用于定位对应回执。
        c.setup(previous["key"] == key and str(uuid.UUID(previous_id)) == previous_id,  # 校验日志内部请求键及编号的 UUID 规范形式。
                "Untrusted installation journal")  # 不可信记录不能建立续装关系。
        prior = c.safe_path(c.ROOT / ".install" / "receipts" / (previous_id + ".json"), private=True)  # 以旧编号定位同工程的结果记录。
        if prior.exists():  # 若历史尝试已经写出回执，须用该回执核实续装关系。
            observed(prior)  # 先确认旧回执为稳定且边界安全的普通文件。
            old = c.read_json(prior, unique_keys=True)  # 按唯一键读取，避免歧义字段改变状态判断。
            c.setup(old.get("schema") == c.RECEIPT_SCHEMA and old.get("install_id") == previous_id  # 同时核对回执格式和日志中的唯一安装编号。
                    and old.get("request_sha256") == key == c.request_key(old),  # 用旧回执内容重算摘要，要求与记录值和当前请求三者一致。
                    "Conflicting previous installation receipt")  # 依据冲突时拒绝关联，不能把另一请求的进度当作本次断点。
            if old.get("status") in ("failed", "partial"):  # 只有失败或部分完成的旧回执可用于续装，已成功的尝试不作断点。
                record["resumed_from"] = previous_id  # 新编号独立保留，另用 resumed_from 指向可复核的旧编号。
        else:  # 中断可能早于旧回执落盘，此时依靠已核对的原请求日志。
            # 若进程在回执生成前中断，原请求日志仍能说明上次尝试的编号。
            record["resumed_from"] = previous_id  # 关联旧尝试，不覆盖它的独立编号和历史回执。
    temp = path.with_name(record["install_id"] + ".tmp")  # 以本次新编号命名暂存日志。
    c.write_json(temp, {"key": key, "install_id": record["install_id"]})  # 只在工作日志内保留请求摘要与本次编号。
    os.replace(temp, path)  # 替换同一请求的工作指针，以便下次恢复。
    return key  # 返回绑定本次材料的请求键。


# 用途　将已验证的候选整组加入目标并完成成功登记
# 参数　dirs 为目录映射，plan 为分发定义，record 为本次记录，key 为请求摘要，missing 为原先缺件配对列表
# 返回与影响　成功保存登记并尝试清标记；遇错时逆序撤回本次新增文件，保留原有资产
# 上下游　install → commit → 业务加载前检查和后续重试
# 例子与预期　首次安装写成功回执时若失败，新增文件退回缓存；已有合格布局重新登记失败时保留先前合法记录。
def commit(dirs, plan, record, key, missing):  # 在目录锁仍由调用者持有时完成核验和登记。
    # 只填原来不存在的位置。进程意外退出后，事务标记阻止读取未完成的新集合。
    # 可捕获的错误会将本轮加入的文件退回同一文件系统的缓存。
    markers, inherited, promoted = [], set(), []  # 分别追踪待清理标记、已有的中断标记和本次已改名文件。
    try:  # 下面任一环节出错，都要依据这些记录处理已完成的修改。
        for folder in dirs.values():  # 所有涉及的目录都要先处理状态标记。
            marker = folder / c.PENDING  # 标记位于实际目录，能让另一个读取者识别尚未完成的提交。
            if marker.exists():  # 重跑时可能碰到此前中断或清理遗留的标记。
                prior = c.read_json(marker, unique_keys=True)  # 读取旧标记时拒绝重复键，避免编号或摘要产生歧义。
                c.setup(prior.get("key") == key, "Rerun the original install command")  # 请求改变后不能接管另一轮未完成的工作。
                if not missing and prior.get("install_id") and c.registered(dirs, prior["install_id"], key):  # 若目标已齐且旧编号与请求确有成功回执，沿用该有效标记。
                    # 重登记失败不能破坏上一次已提交的有效布局。
                    markers.append(marker)  # 成功后仍需要尝试清理这个旧标记。
                    inherited.add(marker)  # 若这次登记失败，保留旧标记及其原有成功依据。
                    continue  # 跳过改写标记，避免旧状态依赖本次能否成功。
                inherited.add(marker)  # 其他遗留标记需要在失败时继续阻止不完整启用。
                fresh = marker.parent / c.CACHE / key / ("marker-" + record["install_id"])  # 在对应缓存内为本次尝试准备新的标记路径。
                atomic_record(fresh, {"key": key, "install_id": record["install_id"]})  # 先把本次请求摘要及尝试编号完整写出。
                os.replace(fresh, marker)  # 将遗留标记替换为本次待确认的状态。
                markers.append(marker)  # 记下改写后的路径，供后续清场处理。
            elif any(target(dirs, r).parent == folder for r, _ in missing):  # 当前目录无标记时，仅为要新增文件的组设置标记。
                atomic_record(marker, {"key": key, "install_id": record["install_id"]})  # 在文件进入正式位置前，留下未完成提交的识别信息。
                markers.append(marker)  # 本次新建标记在安全回退后可以删除。
        for row, _ in missing:  # 各目录都准备好标记后再逐个处理缺件。
            dest = target(dirs, row)  # 确认文件最终进入的配置目录。
            src = c.safe_path(dest.parent / c.CACHE / key / dest.name, private=True)  # 从同盘且同一请求的缓存取出候选路径。
            c.setup(not os.path.lexists(dest) and matches(src, row), "Candidate changed")  # 目标必须仍空缺，暂存文件还要与预期大小及摘要相符。
            os.rename(src, dest)  # 同盘改名使完整文件出现在目标位置，整组仍待登记。
            promoted.append((src, dest, row))  # 记录前后位置及预期身份，必要时按原路取回。
        for row, item in zip(plan["files"], record["items"][1:], strict=True):  # 重新对齐所有外部文件及回执条目，包括本次未移动的原件。
            c.setup(matches(target(dirs, row), row, item), "Target changed before registration")  # 观察最终位置的实际内容，发现任何变动就停止登记。
        for folder_key, folder in dirs.items():  # 再核三组目录，避免只检查已知文件而遗漏额外对象。
            names = {r["source_path"] for r in plan["files"] if str(Path(r["path"]).parent) == folder_key}  # 逐组构建当前允许出现的资产名称集合。
            c.validate_directory(folder, names, pending=True)  # 允许受控的待提交标记存在，其余仍执行目录安全检查。
        current, threshold = c.delivery()  # 临近提交再读工程分发定义与阈值身份。
        c.setup(current == plan and matches(c.CFG / "thresholds.tsv", threshold),  # 比较本次计划并按当前清单复查工程阈值。
                "Definitions changed before registration")  # 避免把按两套计算定义准备的文件登记到一起。
        record["phase"] = "receipt"  # 标明下一步将写最终回执，出错时不得冒充已完成。
        set_result(record, "success")  # 在内存中组装带结束时间与启用标志的候选记录。
        c.setup(c.valid_registration(record, record["install_id"], dirs, plan, threshold),  # 用业务读取登记时的同一规则检查整份记录。
                "Incomplete success receipt")  # 字段不全或相互矛盾时禁止写出成功回执。
        save_receipt(record)  # 本工程的完整成功回执落盘后才有登记依据。
    except BaseException:  # 包含用户中断在内的异常都进入回退检查。
        for src, dest, row in reversed(promoted):  # 只逆序处理本次已移动的新增文件，保留原本合格的文件。
            c.setup(not os.path.lexists(src) and matches(dest, row), "Interrupted activation; retry")  # 回退前确认缓存目标仍空缺且正式位置内容没有被换掉。
            os.rename(dest, src)  # 把本轮新增文件退回原缓存，给重试保留已核材料。
        # 异常退出时保留以前的中断标记，直到同一请求重跑成功。
        for marker in markers:  # 文件回退完成后逐一判断标记是否可清。
            if marker not in inherited:  # 只移除本轮新建的标记，保留继承的阻断状态。
                marker.unlink()  # 对应新增文件已经回退，可以清除该路径上的新标记。
        raise  # 将失败继续交由上层处理，不能报告安装成功。
    for marker in markers:  # 到达此处时已有落盘的合格成功回执。
        try:  # 把每个标记的清场错误独立处理。
            marker.unlink()  # 移除已不再需要的标记。
        except OSError:  # 单个文件删除失败可能使标记仍留在目录中。
            # 成功回执已对应本次标记和布局，清理失败不撤销已生效的登记。
            print("Committed. Marker cleanup pending; rerun original command.", file=sys.stderr)  # 提示重跑以便清理，既有登记仍可由编号和摘要核实。


# 用途　协调本地核验、预检、材料准备和整组登记
# 参数　args 为解析后的安装参数，record 为本次尝试的可变字典
# 返回与影响　成功时登记整组并更新回执，发生异常则交给 run 按所在阶段处理
# 上下游　run → install → describe、stage 和 commit
# 例子与预期　默认安装时仅缺 tokenization_ntv3.py，预检将提示固定修订 C 和缺失文件名，不探测上游或下载源码。
def install(args, record):  # 每一阶段只有通过后才能进入下一阶段。
    dirs, plan = describe(args, record)  # 先核配置、固定分发定义和项目阈值。
    record["phase"] = "preflight"  # 接下来检查实际目录、材料和空间。
    key = record["request_sha256"] = c.request_key(record)  # 将本次请求摘要同时用于工作日志、缓存分区和正式回执。
    with ExitStack() as locks:  # 统一管理数量不固定的目录锁，异常时也逐一释放。
        for folder in sorted(dirs.values()):  # 按确定顺序处理已有路径。
            if folder.exists():  # 已存在的目录先加锁，缺失目录在预检后再创建。
                locks.enter_context(exclusive(folder))  # 当前尝试未结束前不让另一安装者同时修改该目录。
        c.check_markers(dirs, retry_key=key)  # 核查遗留事务，允许同一请求按原策略恢复，禁止借新请求越过未完成登记。
        missing = scan(plan, dirs, record["items"], pending=True)  # 在锁内复查目标并列出未合格的文件。
        in_place = record["source_dir"] is None or all(  # 没有外部来源或来源与NTv3 模型、配套源码和 RF 权重目录完全同址时，无法从另一目录补齐配套源码。
            Path(record["source_dir"]) / rel == dest for rel, dest in dirs.items())  # 逐个比较来源根下的逻辑路径和实际目标，三个都相同才认定同址。
        vendor = [r["path"] for r, item in missing if r["source_id"] == "vendor"  # 从所有不合格项中单独找出四份配套源码涉及的路径。
                  and (in_place or item["status"] == "invalid")]  # 原位缺件或现有文件损坏须先处理，异址导入允许补缺但不覆盖坏件。
        c.setup(not vendor, "Supply original files from InstaDeepAI/ntv3_base_model at "  # 明确告知配套源码的官方仓库，不自动探测或获取这些文件。
                + c.VENDOR_REVISION + ": " + ", ".join(vendor))  # 列出固定修订 C 和出错文件名，便于用户按原名补齐。
        if args.offline is None:  # 默认安装虽可按需联网，仍要先核实用户已备妥 NTv3。
            nt = [r["path"] for r, _ in missing if r["source_id"] == "ntv3"]  # 筛出七件 NTv3 材料中缺失或不合格的路径。
            c.setup(not nt, "NTv3 automatic download unavailable. Provide official files: " + ", ".join(nt))  # 本版未开放 NTv3 自动获取，提示用户从官方取得并核对材料。
        c.setup(not any(entry["status"] == "invalid" for _, entry in missing),  # 对已经存在但内容损坏的对象不直接覆盖。
                "Existing file differs; preserve it and select a clean versioned location")  # 保留原文件，提示另用干净的版本化位置。
        c.setup(not (args.offline is True and missing), "Incomplete in-place offline assets")  # 裸离线只核验原有集合，少任何一件都无法登记。
        origin = source_tree(record["source_dir"], dirs, plan, missing)  # 指定离线根时先核来源，不能以目标已齐为由跳过。
        record["space"] = budget(missing, dirs, key, args.offline is None)  # 分盘估算需要补齐的文件，在线模式还要考虑分卷。
        c.setup(all(v["required_bytes"] <= v["available_bytes"] for v in record["space"].values()),  # 每个涉及的磁盘都须有足够空间。
                "Insufficient free space")  # 预检失败时不进入取件。
        for folder in sorted(dirs.values()):  # 预检通过后处理尚未建立的目录。
            if not folder.exists():  # 已有目录在前面取得了锁。
                c.setup(args.offline is not True, "Missing in-place directory")  # 原地复用不能通过新建模型目录来掩盖缺失。
                folder.mkdir(parents=True, exist_ok=False)  # 目标位置若被其他进程抢先创建则中断，避免误接管。
                locks.enter_context(exclusive(folder))  # 将新建目录的锁也交给同一 ExitStack 管理。
        begin_work(record)  # 记录本次尝试，必要时关联上次中断的安装。
        record["phase"] = "acquire"  # 此后若失败，可能保留部分已核验的材料。
        stage(missing, plan, dirs, origin, key, record)  # 只为实际缺件准备缓存。
        record["phase"] = "activate"  # 标注即将整组加入目标并复核。
        commit(dirs, plan, record, key, missing)  # 文件、定义和登记都合格才算完成。


# 用途　把底层异常转换为适合终端及回执的说明
# 参数　exc 为捕获的异常对象
# 返回与影响　返回过滤后的错误字符串，避免泄露请求或配置细节
# 上下游　run 或 main → diagnostic → 失败报告
# 例子与预期　diagnostic(KeyboardInterrupt()) 返回 Interrupted，普通 OSError 只显示类型和阶段提示。
def diagnostic(exc):  # 保留排障线索，同时限制可输出的原始文本。
    # 避免回显含敏感信息的原始网址、请求头和本地配置值。
    if isinstance(exc, c.Error) and exc.code == 11 and not str(exc).startswith(("Invalid JSON:", "Missing /")):  # 配置类已知错误可展示，但排除包含路径的特定提示。
        return str(exc)  # 复用已筛选的设置错误说明。
    if isinstance(exc, transfer._StatusError):  # 传输层的状态异常仅携带 HTTP 状态码和固定建议。
        return str(exc)  # 保留有助判断访问问题的状态码。
    if isinstance(exc, KeyboardInterrupt):  # 识别用户中途取消。
        return "Interrupted"  # 给出区别于传输失败的简短提示。
    if isinstance(exc, BlockingIOError):  # 非阻塞锁请求遇到占用时可能到达这里。
        return "Installation busy"  # 让用户先排查并发安装。
    return type(exc).__name__ + " during installation or inspection"  # 未识别的错误只保留异常类型，不复制原始消息。


# 用途　管理一次需要回执的安装或复用请求
# 参数　args 为已排除纯检查的解析结果
# 返回与影响　返回 0 或 1，按尝试编号留存本工程记录；无法确认回执时明确失败
# 上下游　main → run → install 和结果处理
# 例子与预期　指定离线来源但项目阈值不符时，回执保留已解析的 source_dir，网络和复制字节数为 0，返回 1。
def run(args):  # 除纯检查外，每次实际尝试都有新编号。
    transport = "online" if args.offline is None else "existing" if args.offline is True else "offline"  # 区分允许按需联网、仅登记现址、从给定离线目录读取。
    record = dict(schema=c.RECEIPT_SCHEMA, access=dict.fromkeys(c.GROUPS, "not_attempted"),  # 回执使用独立的格式版本，各来源访问状态初始均为未尝试。
                  install_id=str(uuid.uuid4()), started_at=c.utc(), phase="setup",  # 每次请求另分配安装编号并记录 UTC 起点，首次失败可能在配置阶段。
                  config_source="explicit" if args.config else  # 显式指定配置时即使文件有错也不退回其他配置。
                  "local" if os.path.lexists(c.CFG / "local.json") else "defaults",  # 未显式指定时区分已有 local.json 和工程缺省值。
                  offline_state={"online": "absent", "existing": "bare", "offline": "directory"}[transport],  # 记录原始离线选项形态，便于检查策略与请求是否相符。
                  transport=transport, source_dir=None, software_version=None, model_version=None,  # 尚未核实的来源路径和版本先留空。
                  deployment=None, assets_sha256=None, contract_sha256=None, delivery_sha256=None,  # 布局及三类配置摘要在读取真实定义后再填。
                  status="in_progress", activated=False, items=[], network_bytes=0, copied_bytes=0)  # 发出请求不代表启用，初始传输和复制量均为零。
    if isinstance(args.offline, str):  # 只有带 DIR 的 --offline 产生独立的来源路径。
        source = c.safe_path(Path(args.offline))  # 相对路径以启动工作目录为基准，检查链接并规范化。
        record["source_dir"] = str(source)  # 先保留本机解析结果，便于配置或阈值失败时定位请求来源。
        if source == c.ROOT or source in c.ROOT.parents:  # 工程及其上级目录作为来源时还要检查与回执区的关系。
            # 仅在NTv3 模型目录、配套源码目录和 RF 目录均原地复用时才允许以工程根为离线来源。
            dirs = c.model_dirs(c.config(args))  # 用同一份配置求出NTv3 模型、配套源码和 RF 权重的路径。
            c.setup(all(source / k == d for k, d in dirs.items()), "Source overlaps receipt storage")  # 仅接受三组目录都完全同址的特殊情况，避免向来源写入回执。
    receipts = c.safe_path(c.ROOT / ".install" / "receipts", private=True)  # 回执属于本工程，不随共享模型目录混放。
    receipts.mkdir(parents=True, exist_ok=True)  # 准备保存结果的私有目录，允许之前已有历史回执。
    c.setup(os.access(receipts, os.W_OK | os.X_OK), "Receipt directory is not writable")  # 无法写入证据时不能继续安装。
    with exclusive(c.ROOT):  # 先独占本工程，再由 install 管理具体模型目录的锁。
        try:  # 根据实际失败阶段选择处理方式。
            install(args, record)  # 按配置、预检、材料准备和提交顺序建立本工程技术登记。
        except (Exception, KeyboardInterrupt) as exc:  # 同时处理常规错误和手动中断。
            if record["phase"] == "receipt":  # 最终登记阶段失败时不能依靠另一份记录宣告成功。
                print("Receipt or activation incomplete. Do not use new files. Retry original command.",  # 明确提示暂勿使用未完成登记的新文件。
                      file=sys.stderr)  # 错误流与正常结果摘要分开。
                return 1  # 返回失败，不再尝试伪造这次写入结果。
            reason = diagnostic(exc)  # 对可以形成失败记录的异常提取受控诊断。
            partial = record["phase"] in ("acquire", "activate")  # 取件或启用期失败可能已留有部分缓存。
            set_result(record, "partial" if partial else "failed")  # 失败和部分完成都必须保持未启用。
            record["error"] = dict(phase=record["phase"], reason=reason, path=record.get("current_item"))  # 在本次错误下记录阶段、原因及能定位的当前文件。
            record["recovery"] = dict(retryable=partial, next_step="Resolve failure and rerun original command",  # 给出恢复方向，保持原命令的联网或离线语义。
                                      verified=[i["path"] for i in record["items"] if i["status"] == "verified"])  # 只把实际通过观测的条目列入已核清单。
            print(reason, file=sys.stderr)  # 向终端说明本次失败原因。
            save_receipt(record)  # 保存失败或部分完成回执，记录故障供下次核查。
    print(f"{record['status']} .install/receipts/{record['install_id']}.json")  # 打印本工程相对路径，用户可按编号查详细记录。
    return 0 if record["activated"] else 1  # 只有成功启用才返回 0。


# 用途　把命令行请求分发给纯检查或需要登记的操作
# 参数　argv 为可选参数列表，省略时使用进程命令行
# 返回与影响　返回状态码，帮助与语法错误由参数解析器处理
# 上下游　脚本入口 → main → inspect 或 run → 进程退出
# 例子与预期　main(['--check']) 在完整兼容但尚未登记时返回 1，不新建回执，与 --offline 合用则退出 2。
def main(argv=None):  # 作为统一的模型维护入口，不参与序列计算。
    args = parse(sys.argv[1:] if argv is None else argv)  # 首先解析参数，避免无效输入触碰安装目录。
    try:  # 捕获无法进入常规登记处理的错误。
        if args.check:  # 纯检查和安装采用独立分支。
            return inspect(args)  # 直接返回只读诊断的状态码，不进入安装与回执流程。
        return run(args)  # 安装、复用和导入返回实际登记结果。
    except (Exception, KeyboardInterrupt) as exc:  # 处理检查失败、无法写入安装证据或用户取消。
        print(diagnostic(exc), file=sys.stderr)  # 只展示经过筛选的诊断。
        if not args.check:  # 纯检查按设计从不写回执，无须提示补登记。
            print("No confirmed installation receipt. Retry after resolving the error.", file=sys.stderr)  # 其他请求若缺乏可靠的结束证据，提示排查后按原命令重试。
        return 1  # 让自动调用方能识别此次操作未成功。


if __name__ == "__main__":  # 仅直接运行脚本时解释当前进程命令行。
    sys.exit(main())  # 把主函数结果作为 shell 可读的退出码。
