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


# 用途　把命令参数解析为明确的检查或安装请求
# 参数　argv 为去掉脚本名的命令行字符串列表
# 返回与影响　返回 Namespace；帮助或参数错误由 argparse 直接退出
# 上下游　main → parse → inspect 或 run
# 例子与预期　parse(['--offline']).offline 为 True，指定来源目录时为字符串，与 --check 同用则退出 2。
def parse(argv):  # 安装选项只在此处解析，不增加业务 CLI 的动作。
    parser = argparse.ArgumentParser(  # 创建独立的安装帮助和参数检查器。
        allow_abbrev=False,  # 拒绝把缩写自动解释为某个完整的安装选项。
        description="Validate and install approved models. Default: reuse, then fetch missing files.",  # 让用户知道默认优先复用、通过检查后才按需获取。
        epilog="For an interrupted install, rerun the exact command. Never change local.json.",  # 提示中断后保留原选项重试，工具不代写本机配置。
    )  # 此时帮助信息已就绪，接下来声明允许的选项。
    parser.add_argument("--config", metavar="FILE", help="whole configuration (default: local.json or project)")  # 选择整份本地配置，未指定时按公共读取规则寻找默认值。
    modes = parser.add_mutually_exclusive_group()  # 纯检查和离线登记会产生不同副作用，禁止混用。
    modes.add_argument("--offline", nargs="?", const=True, metavar="DIR",  # 不给选项为 None，只给选项为 True，提供 DIR 时得到路径字符串。
                       help="never connect; register existing files or import from read-only DIR")  # 两类离线请求都不能在失败后改走网络。
    modes.add_argument("--check", action="store_true",  # 只读开关默认为 False，显式提供后才进入检查。
                       help="only inspect installed files and eligibility; no receipt or activation")  # 只输出诊断，不为纯检查创建安装编号和回执。
    args = parser.parse_args(argv)  # 先拒绝错误组合和未知参数，避免产生安装副作用。
    for flag, value in (("--config", args.config), ("--offline", args.offline)):  # 对两个可含路径值的选项逐个检查。
        if (isinstance(value, str) and not value.strip()) or sum(  # 空字符串和纯空白都不能充当路径。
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


# 用途　为清单条目构造固定来源地址
# 参数　source 为带 kind、repository 和标签或修订的来源字典，name 为单件或分卷文件名
# 返回与影响　返回 HTTPS 地址字符串，不发网络请求
# 上下游　download → url_for → transfer.fetch
# 例子与预期　给出 GitHub 的 v0.5.0rc2 和 stage1.joblib，地址以 /releases/download/v0.5.0rc2/stage1.joblib 结尾。
def url_for(source, name):  # 地址只由核过的来源与文件名组成。
    repo = source["repository"]  # 仓库字段同时包含发布者和项目名。
    if source["kind"] == "github":  # 随机森林文件使用发行标签定位。
        return f"https://github.com/{repo}/releases/download/{source['tag']}/{name}"  # 同一发布下整件和各分卷分别有对应附件。
    return f"https://huggingface.co/{repo}/resolve/{source['revision']}/{name}"  # 模型与配套代码各用自己的获取修订，避免随默认分支漂移。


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
# 参数　args 为解析结果，record 为待填的安装回执或只读报告字典
# 返回与影响　返回实际目录映射与已验分发定义，原地补齐 record，阈值不符立即失败
# 上下游　inspect 或 install → describe → 资产检查与资格判定
# 例子与预期　采用完整定义时 items 共 14 项，第 0 项为项目阈值，其后 13 项是外部文件。
def describe(args, record):  # 纯检查和安装都从同一份定义出发。
    cfg = c.config(args)  # 从显式文件、本地文件或缺省设置选择配置。
    dirs = c.model_dirs(cfg)  # 验证三个目录键的完整性并统一解析路径。
    record.update(config_sha256=cfg["config_source"]["sha256"],  # 配置变动可通过文件内容摘要追踪。
                  config_file=cfg["config_source"]["file"],  # 记录实际选中的配置文件，未用文件时保留空值。
                  location={k: str(v) for k, v in dirs.items()},  # 使用字符串记录目标目录，便于 JSON 回读。
                  deployment=c.deployment(dirs),  # 区分完全位于工程内与含外部路径的部署。
                  layout_id=c.layout_id(dirs))  # 把本工程、分发定义和三个目录绑定为同一布局。
    plan, threshold = c.delivery()  # 读取核准分发定义，同时取出随工程提供的阈值条目。
    record.update(software_version=plan["software_compat"]["release"],  # 保留与分发定义匹配的软件版本。
                  model_version=plan["model_version"], delivery_sha256=c.DELIVERY,  # 分开记录模型版本和整份分发文件的身份。
                  assets_sha256=plan["assets_sha256"], contract_sha256=plan["contract_sha256"],  # 资产清单与计算定义分别核验，互不替代。
                  compatibility=plan["software_compat"], licence={"sources": plan["sources"]})  # 兼容信息与许可都是对象，许可中的 sources 列表按来源分别保留使用和再分发依据。
    record["items"] = [info(threshold)] + [info(row) for row in plan["files"]]  # 三组外部材料为 7 件模型、4 件源码和 2 件随机森林权重，分卷另记。
    local = record["items"][0]  # 索引 0 固定对应工程内的阈值文件。
    local["action"] = "reused"  # 阈值只从当前工程读取，不从外部模型目录补齐。
    c.setup(matches(c.safe_path(c.ROOT / threshold["path"]), threshold, local),  # 检查安全路径及阈值实物，现场结果写回第 0 项。
            "Project thresholds failed verification")  # 阈值改变时在安装前停止，防止运行判定标准漂移。
    return dirs, plan  # 返回后仍须分别判断使用资格和外部资产完整性。


# 用途　盘点三个目标目录并分离合格与不合格项
# 参数　plan 为分发定义，dirs 为实际目录，items 为回执条目列表，pending 控制是否允许目录中出现待提交标记
# 返回与影响　更新实测值，返回缺失或不匹配的清单和回执条目配对列表
# 上下游　inspect、install → scan → 缺口报告或安装预检
# 例子与预期　13 件中只有 stage2.joblib 不存在时，返回一对条目且其状态为 missing。
def scan(plan, dirs, items, *, pending=False):  # 先检查目录边界，再核各文件。
    for key, folder in dirs.items():  # 依次检查每个逻辑目录及其实际位置。
        names = {r["source_path"] for r in plan["files"] if str(Path(r["path"]).parent) == key}  # 从分发清单提取该组许可出现的文件名。
        c.validate_directory(folder, names, pending=pending)  # 未知对象、异常链接或不允许的标记都会中止。
    missing = []  # 待处理列表起初为空。
    for row, entry in zip(plan["files"], items[1:], strict=True):  # 跳过已核的阈值，严格对齐 13 件资产和相应回执条目。
        if matches(target(dirs, row), row, entry):  # 按配置映射到磁盘，并把实测状态写进 entry。
            entry["action"] = "reused"  # 合格原件保留，后续无须重复获取。
        else:  # 未命中可能是缺件，也可能是已有文件损坏。
            missing.append((row, entry))  # 保留定义与实际状态的关联，让上层决定能否补齐。
    return missing  # 返回缺口清单，安装时还要排除禁止覆盖的 invalid。


# 用途　只读诊断文件、许可状态与待提交标记
# 参数　args 为含配置选择的 --check 参数对象
# 返回与影响　正常返回 None 并打印检查结果，失败上抛，不写安装回执或启用文件
# 上下游　main → inspect → 终端和退出状态
# 例子与预期　资格仍为 pending 时，即使文件全部匹配也不能返回安装成功，main 退出 1。
def inspect(args):  # 该分支不进入登记流程。
    report = {}  # 仅在内存中保留这次只读检查的条目。
    dirs, plan = describe(args, report)  # 解析目标布局并核验配置与工程阈值。
    c.check_markers(dirs)  # 若残留标记，必须匹配该次提交的有效回执和请求摘要。
    gaps = scan(plan, dirs, report["items"], pending=True)  # 允许已经过核查的标记留在原处，不在检查中清场。
    for item in report["items"]:  # 逐条显示阈值和外部文件的观测值。
        print(item["status"], item["path"], item["actual_bytes"], item["actual_sha256"])  # 输出清单路径、状态、实际长度和摘要供复查。
    for source in plan["sources"]:  # 按来源分别说明使用条件和再分发条件。
        print(source["source_id"], "usage=" + source["usage_status"],  # 列出当前来源和使用状态。
              "redistribution=" + source["redistribution_status"])  # 同时显示再分发状态，二者不能相互推定。
    print(f"Verified {len(plan['files']) - len(gaps)}/13 external assets and project threshold.")  # 分母只含外部 13 件，工程阈值另列。
    c.require_usage(plan)  # 字节合格仍须具备相应使用依据。
    c.setup(not gaps, "Missing or invalid assets")  # 确认没有缺件或与清单不符的现有文件。
    print("Inspection only. Registration unchanged.")  # 告知用户本次没有改变登记状态。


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


# 用途　按清单获取整件或顺序下载并合并分卷
# 参数　source 为固定来源，row 为目标定义，dest 为缓存路径，item 为当前条目，stats 为本次统计字典
# 返回与影响　更新获取动作、分卷状态和流量，结果停留在缓存
# 上下游　stage → download → transfer.fetch 或 combine
# 例子与预期　按正式清单，stage1.joblib 走整件，stage2.joblib 按 22 卷逐件复核后再验整件。
def download(source, row, dest, item, stats):  # 分发附件的数量与运行时文件数分别处理。
    if row["assembly"] == "single":  # 按分发定义决定是否需要组装。
        transfer.fetch(url_for(source, row["source_path"]), dest, row, stats)  # 将固定修订或发行标签对应的地址交给传输层。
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
    sources = {s["source_id"]: s for s in plan["sources"]}  # 用来源编号索引不同仓库与发行标签。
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
        # scan() already verified every target. Never copy back into the same tree.
        c.setup(not missing, "Incomplete in-place offline assets")  # 同址时复用已完成的目标检查，不能有任何缺口。
        return origin  # 返回根目录供记录对应，同址没有待复制项。
    for folder in (*dirs.values(), c.ROOT / ".install"):  # 逐一检查三组目标及本工程安装记录目录。
        c.setup(origin != folder and origin not in folder.parents and folder not in origin.parents,  # 异址来源与上述目录不能相同，也不能互为上下级。
                "Offline source must be independent of destination and receipts")  # 防止写入目标或回执时意外改变只读来源。
    # A supplied source must stand on its own, even when no copies are needed.
    for key in dirs:  # 外部完整来源必须具备三组材料。
        source = c.safe_path(origin / key)  # 依次拼出模型、配套代码及 RF 的标准子目录并检查路径。
        c.setup(source.is_dir() and os.access(source, os.R_OK | os.X_OK),  # 单独确认每一组的读取与遍历权限。
                "Missing or unreadable offline directory: " + key)  # 给出缺失或不可读的逻辑目录名称。
        c.validate_directory(source, {r["source_path"] for r in plan["files"]  # 以分发清单限定每个目录内允许出现的文件。
                                      if str(Path(r["path"]).parent) == key})  # 按逻辑父目录分组，防止把其他组文件混入。
    for row in plan["files"]:  # 即使目标没有缺件，异址来源的 13 件也要逐一验。
        c.setup(matches(c.safe_path(origin / row["path"]), row),  # 将来源文件和清单中的大小、摘要同时比对。
                "Offline source missing or invalid: " + row["path"])  # 定位到具体缺件或受损文件后停止，不能改为联网补取。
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
        previous = c.read_json(path)  # 读取上次留下的请求摘要与尝试编号。
        previous_id = previous["install_id"]  # 上次编号稍后用于定位对应回执。
        c.setup(previous["key"] == key and str(uuid.UUID(previous_id)) == previous_id,  # 校验日志内部请求键及编号的 UUID 规范形式。
                "Untrusted installation journal")  # 不可信记录不能建立续装关系。
        prior = c.safe_path(c.ROOT / ".install" / "receipts" / (previous_id + ".json"), private=True)  # 以旧编号定位同工程的结果记录。
        if not prior.exists() or c.read_json(prior).get("status") in ("failed", "partial"):  # 缺结束回执或明确失败、部分完成时可保留前次关联。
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
    # Only absent names can be added. A marker blocks readers after a process crash.
    # On a handled error return newly inserted files to the same filesystem's cache.
    markers, inherited, promoted = [], set(), []  # 分别追踪待清理标记、已有的中断标记和本次已改名文件。
    try:  # 下面任一环节出错，都要依据这些记录处理已完成的修改。
        for folder in dirs.values():  # 所有涉及的目录都要先处理状态标记。
            marker = folder / c.PENDING  # 标记位于实际目录，能让另一个读取者识别尚未完成的提交。
            if marker.exists():  # 重跑时可能碰到此前中断或清理遗留的标记。
                prior = c.read_json(marker, unique_keys=True)  # 读取旧标记时拒绝重复键，避免编号或摘要产生歧义。
                c.setup(prior.get("key") == key, "Rerun the original install command")  # 请求改变后不能接管另一轮未完成的工作。
                if not missing and prior.get("install_id") and c.registered(dirs, prior["install_id"], key):  # 若目标已齐且旧编号与请求确有成功回执，沿用该有效标记。
                    # A failed re-registration must not strand a previously committed layout.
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
        # On failure keep earlier crash markers until the matching rerun succeeds.
        for marker in markers:  # 文件回退完成后逐一判断标记是否可清。
            if marker not in inherited:  # 只移除本轮新建的标记，保留继承的阻断状态。
                marker.unlink()  # 对应新增文件已经回退，可以清除该路径上的新标记。
        raise  # 将失败继续交由上层处理，不能报告安装成功。
    for marker in markers:  # 到达此处时已有落盘的合格成功回执。
        try:  # 把每个标记的清场错误独立处理。
            marker.unlink()  # 移除已不再需要的标记。
        except OSError:  # 单个文件删除失败可能使标记仍留在目录中。
            # The durable receipt already commits this exact marker and layout.
            print("Committed. Marker cleanup pending; rerun original command.", file=sys.stderr)  # 提示重跑以便清理，既有登记仍可由编号和摘要核实。


# 用途　调度一轮安装的资格、预检、取件和登记
# 参数　args 为解析后的安装参数，record 为本次尝试的可变字典
# 返回与影响　成功时登记整组并更新回执，发生异常则交给 run 按所在阶段处理
# 上下游　run → install → describe、stage 和 commit
# 例子与预期　正式清单使用状态为 pending 时在 eligibility 失败，不进入网络获取或离线导入。
def install(args, record):  # 每一阶段只有通过后才能进入下一阶段。
    dirs, plan = describe(args, record)  # 先核配置、固定分发定义和项目阈值。
    record["phase"] = "eligibility"  # 回执记录当前正在判断是否有权使用。
    c.require_usage(plan)  # 未核准使用的来源在此停止，再分发资格不能代替使用资格。
    record["phase"] = "preflight"  # 接下来检查实际目录、材料和空间。
    key = record["request_sha256"] = c.request_key(record)  # 将本次请求摘要同时用于工作日志、缓存分区和正式回执。
    with ExitStack() as locks:  # 统一管理数量不固定的目录锁，异常时也逐一释放。
        for folder in sorted(dirs.values()):  # 按确定顺序处理已有路径。
            if folder.exists():  # 已存在的目录先加锁，缺失目录在预检后再创建。
                locks.enter_context(exclusive(folder))  # 当前尝试未结束前不让另一安装者同时修改该目录。
                marker = c.safe_path(folder / c.PENDING, private=True)  # 在受控目录中寻找此前写入的提交标记。
                if marker.exists():  # 有未清标记时不能直接按普通目录处理。
                    c.setup(marker.is_file() and c.read_json(marker).get("key") == key,  # 仅允许相同请求继续处理已有中断状态。
                            "Unfinished activation; rerun the original command")  # 提示使用原来的配置、来源和获取策略。
        missing = scan(plan, dirs, record["items"], pending=True)  # 在锁内复查目标并列出未合格的文件。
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
    # Only fixed diagnostics, never raw upstream URLs, headers or local config values.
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
# 例子与预期　指定离线目录而使用资格待核时，回执保留已解析的 source_dir，网络和复制计数为 0，返回 1。
def run(args):  # 除纯检查外，每次实际尝试都有新编号。
    transport = "online" if args.offline is None else "existing" if args.offline is True else "offline"  # 区分允许按需联网、仅登记现址、从给定离线目录读取。
    record = dict(schema=1, install_id=str(uuid.uuid4()), started_at=c.utc(), phase="setup",  # 记录结构版本、唯一编号、开始 UTC 及初始阶段。
                  config_source="explicit" if args.config else  # 显式指定配置时即使文件有错也不退回其他配置。
                  "local" if os.path.lexists(c.CFG / "local.json") else "defaults",  # 未显式指定时区分已有 local.json 和工程缺省值。
                  offline_state={"online": "absent", "existing": "bare", "offline": "directory"}[transport],  # 记录原始离线选项形态，便于检查策略与请求是否相符。
                  transport=transport, source_dir=None, software_version=None, model_version=None,  # 尚未核实的来源路径和版本先留空。
                  deployment=None, assets_sha256=None, contract_sha256=None, delivery_sha256=None,  # 布局及三类配置摘要在读取真实定义后再填。
                  status="in_progress", activated=False, items=[], network_bytes=0, copied_bytes=0)  # 发出请求不代表启用，初始传输和复制量均为零。
    if isinstance(args.offline, str):  # 只有带 DIR 的 --offline 产生独立的来源路径。
        source = c.safe_path(Path(args.offline))  # 相对路径以启动工作目录为基准，检查链接并规范化。
        record["source_dir"] = str(source)  # 先留本机定位证据，随后配置、阈值或资格失败也保留此值。
        if source == c.ROOT or source in c.ROOT.parents:  # 工程及其上级目录作为来源时还要检查与回执区的关系。
            # A project root is a legitimate source only for exact in-place reuse.
            dirs = c.model_dirs(c.config(args))  # 用同一份配置求出三个目标地址。
            c.setup(all(source / k == d for k, d in dirs.items()), "Source overlaps receipt storage")  # 仅接受三组目录都完全同址的特殊情况，避免向来源写入回执。
    receipts = c.safe_path(c.ROOT / ".install" / "receipts", private=True)  # 回执属于本工程，不随共享模型目录混放。
    receipts.mkdir(parents=True, exist_ok=True)  # 准备保存结果的私有目录，允许之前已有历史回执。
    c.setup(os.access(receipts, os.W_OK | os.X_OK), "Receipt directory is not writable")  # 无法写入证据时不能继续安装。
    with exclusive(c.ROOT):  # 先独占本工程，再由 install 管理具体模型目录的锁。
        try:  # 根据实际失败阶段选择处理方式。
            install(args, record)  # 进入资格、预检、获取、提交和回执写入流程。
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
# 例子与预期　main(['--check']) 在当前使用资格待核时返回 1，不新建回执，参数冲突由解析器退出 2。
def main(argv=None):  # 作为统一的模型维护入口，不参与序列计算。
    args = parse(sys.argv[1:] if argv is None else argv)  # 首先解析参数，避免无效输入触碰安装目录。
    try:  # 捕获无法进入常规登记处理的错误。
        if args.check:  # 纯检查和安装采用独立分支。
            inspect(args)  # 仅读取配置、已安装对象与资格，结果输出到终端。
            return 0  # 仅当各项检查都通过时返回 0。
        return run(args)  # 安装、复用和导入返回实际登记结果。
    except (Exception, KeyboardInterrupt) as exc:  # 处理检查失败、无法写入安装证据或用户取消。
        print(diagnostic(exc), file=sys.stderr)  # 只展示经过筛选的诊断。
        if not args.check:  # 纯检查按设计从不写回执，无须提示补登记。
            print("No confirmed installation receipt. Retry after resolving the error.", file=sys.stderr)  # 其他请求若缺乏可靠的结束证据，提示排查后按原命令重试。
        return 1  # 让自动调用方能识别此次操作未成功。


if __name__ == "__main__":  # 仅直接运行脚本时解释当前进程命令行。
    sys.exit(main())  # 把主函数结果作为 shell 可读的退出码。
