"""Run-independent contracts, verified inputs, bounded I/O and resource accounting."""  # 各模块共用的规则与运行支持集中在此。

import csv  # 按列解析映射与阈值。
import errno  # 区分磁盘、内存和普通读写错误。
import fcntl  # 对目录施加进程间锁。
import hashlib  # 同时支持文件和内存对象摘要。
import json  # 统一回执及配置的序列化。
import os  # 控制目录句柄与写盘。
import platform  # 记录平台以便复核差异。
import re  # 通过完整匹配核对回执中的摘要与编号格式。
import shutil  # 查询磁盘剩余空间。
import subprocess  # 独立查询设备级采样。
import sys  # 定位已经载入的包和进度输出流。
import threading  # 让监控不阻塞业务循环。
import time  # 使用单调时钟计算耗时。
from collections import deque  # 只留最近一段采样。
from contextlib import contextmanager  # 保证离开锁时清理句柄。
from datetime import datetime, timezone  # 跨机器使用统一时区。
from importlib import metadata  # 不导入模型即可读版本。
from pathlib import Path  # 通过路径对象明确工程边界。

ROOT = Path(__file__).resolve().parents[1]  # 从本文件向上定位，不依赖启动目录。
CFG = ROOT / "config"  # 固定定义随工程移动。
STAGES = ("prepare", "encode", "predict", "aggregate", "write")  # 读文件并入准备阶段，独立读取不建阶段文件。
FILES = {  # 按生成阶段划分可管理文件。
    "prepare": ("details/prepared/record_map.tsv", "fragments.fasta"),  # 映射必需，片段仅供检查。
    "encode": (  # 三个编码文件共同决定一行的含义。
        "details/features/features.npy",  # 矩阵存向量。
        "details/features/feature_index.tsv",  # 索引把向量定位到单位。
        "details/features/features.json",  # 回执绑定两文件及运行条件。
    ),  # 缺一个就不能当作完整编码。
    "predict": ("details/prediction/probabilities.npz", "details/prediction/prediction.json"),  # 七数组与回执共同保存。
    "aggregate": ("record_results.jsonl",),  # 练习保留明细，正式按需导出。
    "write": ("sequence_results.csv",),  # 用户最终查看的唯一主表。
}  # 上面的分组也用于清除失效下游。
MAP, FRAG = FILES["prepare"]  # 将两条准备路径分别命名。
FEATURES, INDEX, F_META = FILES["encode"]  # 按矩阵、索引、依据顺序解包。
PROBS, P_META = FILES["predict"]  # 区分概率实物与计算依据。
JSONL, CSV = "record_results.jsonl", "sequence_results.csv"  # 区分逐条明细和最终交付。
MANAGED = tuple(name for group in FILES.values() for name in group)  # 只识别登记产物，不扫描删除个人文件。
CODES = {  # 这里是进程状态，和记录结论分开。
    0: "SUCCESS",  # 命令成功可同时包含被跳过记录。
    1: "INTERNAL_ERROR",  # 意外异常需查日志。
    2: "CLI_ERROR",  # 先修正参数组合。
    10: "INPUT_ERROR",  # 核对原始文件和记录边界。
    11: "SETUP_ERROR",  # 检查配置或资产。
    12: "STATE_ERROR",  # 当前操作与阶段状态不兼容。
    20: "INTEGRITY_ERROR",  # 材料存在但内容冲突。
    21: "EVIDENCE_MISSING",  # 缺少完成核验的依据。
    30: "COMPUTE_ERROR",  # 计算本身不能安全继续。
    31: "RESOURCE_ERROR",  # 检查内存、显存和空间。
    32: "IO_ERROR",  # 检查存储读写。
    40: "BUSY",  # 等目录空闲后再尝试。
}  # 固定十二类退出结果。
MANIFEST = "03a719bb355cb7a221d6ae60bb12dd7716eb9b28d8b68252eb2788dce19e66cc"  # 防止本地资产清单和资产同时漂移。
MAP_FIELDS = (  # 映射同时表达记录和单位。
    "row_index record_id header length_bp sequence_sha256 unit_id segment_index "  # 前部保留原序及单位身份。
    "start_bp stop_bp weight unit_sha256 plan_status reason"  # 后部保存位置、计算资格和原因。
).split()  # 拆出 13 个字段名。
INDEX_FIELDS = "feature_index unit_id unit_length_bp unit_sha256".split()  # 只有真正编码的单位进入四列索引。


class Error(Exception):  # 用同一异常向上传递业务退出码。
    # 用途　把命令状态和人可读原因绑定
    # 参数　self 为当前实例，code 为命令退出码，message 为诊断文本
    # 返回与影响　初始化异常实例
    # 上下游　require 或直接构造 → 入口异常处理
    # 例子与预期　Error(21,'missing').code 为 21。
    def __init__(self, code, message):  # 把命令状态和人可读原因绑定。
        self.code = code  # 让入口能稳定区分原因类型。
        super().__init__(str(message))  # 保留异常文本用于人读。


# 用途　把前置条件集中成统一的检查
# 参数　ok 为检查结果，msg 为未通过时的提示，code 为命令退出码
# 返回与影响　通过时无返回值
# 上下游　各阶段 → require → 正常继续或入口报错
# 例子与预期　require(False,'bad') 抛出 20。
def require(ok, msg, code=20):  # 把前置条件集中成统一的检查。
    if not ok:  # 条件不成立时才报告错误。
        raise Error(code, msg)  # 沿用调用者指定的退出类别。


# 用途　按异常性质决定进程返回值
# 参数　exc 为原始异常
# 返回与影响　整数
# 上下游　入口捕获 → 终端与失败报告
# 例子与预期　error_code(MemoryError()) 得到 31。
def error_code(exc):  # 按异常性质决定进程返回值。
    if isinstance(exc, Error):  # 先识别已有业务错误。
        return exc.code  # 避免将明确错误抹成内部异常。
    if isinstance(exc, MemoryError) or "out of memory" in str(exc).lower():  # 兼容系统和设备两种内存错误形式。
        return 31  # 资源问题可据此调整运行条件。
    if isinstance(exc, OSError):  # 对系统调用问题再次区分。
        return 31 if exc.errno in (errno.ENOMEM, errno.ENOSPC, errno.EDQUOT) else 32  # 空间或配额耗尽和普通 I/O 分开。
    return 1  # 其他意外保留内部异常类别。


# 用途　用统一时区记录事件
# 参数　fmt 为格式
# 返回与影响　UTC 时间文本
# 上下游　分配任务或输出进度 → 文件名或日志
# 例子与预期　utc('%Y') 得到调用时 UTC 年份的四位数字。
def utc(fmt="%Y-%m-%dT%H:%M:%SZ"):  # 用统一时区记录事件。
    return datetime.now(timezone.utc).strftime(fmt)  # 用时区明确的时刻生成字符串。


# 用途　对已有字节计算内容身份
# 参数　data 为内存字节
# 返回与影响　64 位十六进制文本
# 上下游　准备或对象签名 → 身份比对
# 例子与预期　digest(b'') 的前八位为 e3b0c442。
def digest(data):  # 对已有字节计算内容身份。
    return hashlib.sha256(data).hexdigest()  # 摘要取决于字节而非路径名。


# 用途　流式核实文件本身
# 参数　path 指向已存在且可读的单个文件。以二进制流计算原始字节的 SHA-256，gzip 文件也按压缩字节求摘要。
# 返回与影响　文件的十六进制摘要
# 上下游　资产、产物或输入核查 → 回执
# 例子与预期　同一份 T6 复制后再求 sha，两值相等。
def sha(path):  # 流式核实文件本身。
    with Path(path).open("rb") as src:  # 不转换换行或解压输入。
        return hashlib.file_digest(src, "sha256").hexdigest()  # 逐块读取，内存不随文件等比例上涨。


# 用途　定义稳定的 JSON 文本
# 参数　value 为待转换值
# 返回与影响　无多余间隔的字符串
# 上下游　signature 或写明细 → UTF-8 编码
# 例子与预期　compact({'b':2,'a':1}) 的 a 在 b 前。
def compact(value):  # 定义稳定的 JSON 文本。
    return json.dumps(  # 返回统一格式以便跨机器复查。
        value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")  # 固定键序并拒绝非标准数。
    )  # 展示格式不会参与签名。


# 用途　忽略键插入次序判断对象身份
# 参数　value 为待转换值
# 返回与影响　对象摘要字符串
# 上下游　规则或提交 → 下次核验
# 例子与预期　调换同一字典两键的插入次序，摘要保持一致。
def signature(value):  # 忽略键插入次序判断对象身份。
    return digest(compact(value).encode())  # 把同义字典变成相同的字节序列。


# 用途　严格解析 JSON 数值，可选择拒绝重复键
# 参数　value 为 JSON 文本或字节，unique_keys 为关键字开关，默认关闭
# 返回与影响　返回解码对象，非标准常量和启用检查后的重复键触发 ValueError
# 上下游　配置或回执字节 → strict_json → 安装和运行校验
# 例子与预期　strict_json('null') 得到 None，strict_json('{"a":1,"a":2}', unique_keys=True) 被拒绝。
def strict_json(value, *, unique_keys=False):  # 反序列化前明确是否允许一个对象中存在同名字段。
    # 用途　拒绝非标准数
    # 参数　token 为当前词项
    # 返回与影响　抛出 ValueError
    # 上下游　JSON 解码器 → strict_json 异常分支
    # 例子与预期　读取 Infinity 时回调，不能产生可用分数。
    def reject(token):  # 拒绝非标准数。
        raise ValueError("non-finite JSON value: " + token)  # 把非法数字直接定位到常量。

    # 用途　在对象转为字典时发现重复键
    # 参数　pairs 为解码器给出的有序键值对列表
    # 返回与影响　返回键互异的字典，发现重复键时抛出 ValueError
    # 上下游　开启 unique_keys 的 strict_json → 每一层对象 → 解码结果
    # 例子与预期　收到 [('mode',1),('mode',2)] 时两项会合成一键，因此拒绝。
    def unique(pairs):  # 解码器按对象交出尚未合并的键值对。
        obj = dict(pairs)  # 先模拟通常的映射构造，得到每个键的最后一个值。
        if len(obj) != len(pairs):  # 同名键会让映射项数小于原始键值对数。
            raise ValueError("Duplicate JSON key")  # 阻止后写的值悄悄覆盖前一个值。
        return obj  # 键互异时直接交回字典，保留嵌套对象。

    return json.loads(value, parse_constant=reject, object_pairs_hook=unique if unique_keys else None)  # 无论是否检查重复键，都拒绝 NaN、Infinity 等非标准常量。


# 用途　区分 JSON 文件缺失与内容损坏
# 参数　path 指向需读取的 UTF-8 JSON 文件，可带 BOM。missing 和 corrupt 分别控制缺件与解码错误码，unique_keys 决定是否拒绝重复键
# 返回与影响　返回解析结果，缺失默认报 21，格式异常默认报 20
# 上下游　配置、运行回执或安装标记 → strict_json → 调用方
# 例子与预期　读取截断的配置并指定 missing=11、corrupt=11 时报告 11。
def read_json(path, missing=21, corrupt=20, *, unique_keys=False):  # 不同调用者可分别规定缺件、损坏的错误码和同名键策略。
    require(path.is_file(), f"Missing {path}", missing)  # 路径缺失与内容损坏分开报告。
    try:  # 捕获原始原因以帮助定位。
        return strict_json(path.read_text(encoding="utf-8-sig"), unique_keys=unique_keys)  # 以 UTF-8 兼容 BOM 读取，把同名键策略传到每层对象。
    except (UnicodeError, ValueError) as exc:  # 区分解码错误和文件不存在。
        raise Error(corrupt, f"Invalid JSON: {path}: {exc}") from exc  # 附上出错文件与解析原因。


# 用途　以独占创建方式保存回执
# 参数　path 是待新建的 UTF-8 JSON 文件路径。先创建缺失的父目录，打开文件时父目录须存在且可写。以 x 模式排他创建，已有同名目标会失败。obj 为可序列化的对象。
# 返回与影响　无返回值
# 上下游　暂存步骤 → 磁盘 → 事务提交
# 例子与预期　新路径写入 {'n':2} 可回读，第二次直接创建同名文件失败。
def write_json(path, obj):  # 以独占创建方式保存回执。
    path.parent.mkdir(parents=True, exist_ok=True)  # 支持在新暂存层下建立目录。
    with path.open("x", encoding="utf-8", newline="\n") as out:  # 禁止悄悄覆盖已有依据。
        out.write(  # 保留可供人读的排版。
            json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"  # 排序以便逐次比对，拒绝非有限数字。
        )  # 单文件回执有别于压缩的一行明细。
        out.flush()  # 先清用户态缓冲。
        os.fsync(out.fileno())  # 要求系统同步已写入内容。


# 用途　逐条检查 TSV 列结构
# 参数　path 指向已存在、可读且以制表符分列的 UTF-8 TSV 文件。fields 给出列名及顺序，首行须完全匹配，后续每行逐列读取。
# 返回与影响　逐行产生字符串字典
# 上下游　索引、映射或阈值 → 下游循环
# 例子与预期　对四列索引删去末列，读取即报错。
def table(path, fields):  # 逐条检查 TSV 列结构。
    with path.open(encoding="utf-8", newline="") as src:  # 保留带引号的内嵌换行。
        try:  # 将解析问题统一映射成内容损坏。
            reader = csv.DictReader(src, delimiter="\t", strict=True)  # 以制表符分列，首行作为键。
            require(reader.fieldnames == fields, f"Bad header: {path}")  # 列顺序也属于契约。
            for row in reader:  # 逐行校验后再交给使用者。
                require(  # 检测行长与表头的偏差。
                    None not in row and None not in row.values(),  # 多列时会有空键，少列时会有空值。
                    f"Bad row: {path}:{reader.line_num}",  # 报告解析器所处的实际文本行。
                )  # 空字符串仍是合法的空单元格。
                yield row  # 让下游增量消费。
        except (csv.Error, UnicodeError) as exc:  # 引号不匹配或编码异常都拒绝。
            raise Error(20, f"Invalid TSV: {path}") from exc  # 把文件位置传给入口。


# 用途　统一相对路径基准
# 参数　value 为待转换值
# 返回与影响　Path
# 上下游　配置 → 本机实际文件
# 例子与预期　path_for('runs') 指向工程根下的 runs。
def path_for(value):  # 统一相对路径基准。
    path = Path(value).expanduser()  # 展开用户主目录缩写。
    return path if path.is_absolute() else ROOT / path  # 相对资源按工程根解释。


# 用途　安装和业务入口共用配置选择规则
# 参数　options 为已解析选项，含 config，业务调用还可指定 device、batch_size
# 返回与影响　返回配置字典并记录文件身份和显式覆盖。目录部分填写时报 11
# 上下游　命令行解析 → config → 安装位置或计算资源计划
# 例子与预期　本机批量为 2 且本次 --batch-size 1 时生效值为 1。nt_dir、vendor_dir、rf_dir 这三个键全缺时沿用工程内布局。
def config(options):  # 同时供安装和业务入口解析本机资源。
    data = {  # 先建立无本机文件时的资源配置。
        "device": "cuda",  # 只选定缺省值，不在解析配置时探测显卡。
        "batch_size": 1,  # 保守地每批一个单位。
        "threads": 4,  # 限制基础库线程数。
        "rf_block": 512,  # 森林每块最多 512 行。
        "max_batch_bases": 10112,  # 还要约束同批总长度。
        "run_root": "runs",  # 新任务统一放在运行根下。
    }  # 后续按本机和显式参数覆盖。
    if options.config is not None:  # 区分用户没有给参数和显式传入空字符串。
        setup(str(options.config).strip(), "Empty configuration path")  # 空白文件名也要报错，避免误选默认配置。
    file = Path(options.config) if options.config else CFG / "local.json"  # 命令中的相对文件名基于启动目录，无显式路径才选工程配置。
    data["config_source"] = {"resources": "defaults", "file": None, "sha256": None, "overrides": []}  # 记录来源便于确认哪个值生效。
    if options.config or os.path.lexists(file):  # 显式配置必须读取，默认位置有断链也要检查。
        safe_path(file, private=True)  # 允许项目内部路径，仍然拒绝路径中的符号链接。
        require(file.is_file(), "Missing local configuration", 11)  # 指定文件不存在应明确报错。
        file_sha = sha(file)  # 载入前记录字节身份。
        local = read_json(file, 11, 11, unique_keys=True)  # 配置必须唯一解释，重复键和格式错误都按设置问题处理。
        require(sha(file) == file_sha, "Configuration changed during load", 11)  # 防止读取期间文件变动。
        require(  # 检查本地可修改的边界。
            isinstance(local, dict)  # 必须是键值对象。
            and set(local) <= (set(data) - {"config_source"}) | {"nt_dir", "vendor_dir", "rf_dir"},  # 只允许指定资源和三个资产位置。
            "Invalid local configuration keys",  # 拼写错误不能悄然丢弃。
            11,  # 按设置类错误处理。
        )  # 禁止覆盖内部追踪结构。
        data.update(local)  # 配置值覆盖项目缺省。
        data["config_source"].update(  # 将实际使用的文件与值来源相连。
            resources="config", file=str(file.resolve()), sha256=file_sha, keys=sorted(local)  # 绝对路径便于复查，摘要判断内容。
        )  # 此时尚未应用本次命令参数。
    for key in ("device", "batch_size"):  # 命令只开放这两种资源覆盖。
        if getattr(options, key, None) is not None:  # 未显式提供时沿用原配置。
            data[key] = getattr(options, key)  # 本次值具有更高优先级。
            data["config_source"]["overrides"].append(key)  # 保留覆盖项以解释差异。
    for k in ("batch_size", "threads", "max_batch_bases", "rf_block"):  # 逐一核准资源限制。
        require(type(data[k]) is int and data[k] > 0, f"Invalid {k}", 11)  # 正整数不包括布尔值。
    require(data["device"] in ("cpu", "cuda"), "Invalid device", 11)  # 设备只可取两种已支持值。
    for key in ("nt_dir", "vendor_dir", "rf_dir", "run_root"):  # 检查配置指定的NTv3 模型、配套源码、RF 权重位置和运行根目录。
        if key in data:  # 此处只验已有值，三键是否齐全交给 model_dirs。
            require(isinstance(data[key], str) and data[key].strip(), "Invalid " + key, 11)  # 不允许用空白伪装已配置。
    model_dirs(data)  # 先验完整性，避免补默认值时把半份外部配置混入工程内目录。
    for key, default in MODEL_DIRS.items():  # nt_dir、vendor_dir、rf_dir都没给时使用工程内布局。
        data.setdefault(key, default)  # 仅补缺省键，保留显式提供的路径文本。
    return data  # 安装工具和计算入口共用这份已检查的资源配置。


# 固定可信摘要放在软件中，不能随用户配置或网络响应替换。
DELIVERY = "903a41eacdd455106122c3f7060b36423a99e1df3f00d5fa8e473873dad0d18c"  # 核对发布的分发文件原始字节，防止只替换清单就能改变来源。
MODEL_DIRS = {"nt_dir": "models/ntv3", "vendor_dir": "vendor/ntv3", "rf_dir": "models/rf"}  # 配置名映射到清单父目录，后者也充当默认相对路径。
CACHE = ".incfinder-cache"  # 暂存尚未纳入最终位置的材料。
PENDING = ".incfinder-pending"  # 目录中的此标记提示还要核对提交是否真正完成。


# 用途　按设置类错误处理前置条件
# 参数　ok 为检查结果，message 为不合格时的说明
# 返回与影响　通过则返回 None，否则抛出 Error(11, message)
# 上下游　安装或加载校验 → require → 相应入口的错误处理
# 例子与预期　setup(False,'bad path') 抛出带错误码 11 的异常，安装入口另映射为失败退出。
def setup(ok, message):  # 将安装前置条件统一接到公共错误处理。
    require(ok, message, 11)  # 条件不满足时抛出带设置错误码 11 的异常。


# 用途　逐级查明目标路径是否经过符号链接
# 参数　path 为路径文本或 Path，private=True 允许配置或回执使用保留目录名
# 返回与影响　返回规范绝对 Path，不创建对象，遇不合格路径报 11
# 上下游　本机配置、安装和加载前校验 → 路径定位
# 例子与预期　普通路径含 .incfinder-cache 时拒绝，private=True 也不能接受到其他目录的链接。
def safe_path(path, *, private=False):  # 路径检查覆盖目标本身及全部父目录。
    """Examine path components before resolving. Never follow a link into another tree."""  # 检查后才规范化，避免丢掉经过链接的路径段。
    path = Path(path).absolute()  # 将相对值补成绝对路径，此时保留中间的上级目录符号。
    # 要先查链接再折叠上级目录，否则 link/../file 会隐去 link。
    if not private:  # 配置、回执等内部路径可使用专用位置。
        setup(not {CACHE, PENDING, ".install", ".git"}.intersection(path.parts),  # 普通模型路径不能穿过缓存、启用标记、登记或版本库目录。
              "Reserved directory cannot supply models")  # 防止把临时文件或工程记录当作模型来源。
    for component in (*reversed(path.parents), path):  # 按根、逐级父目录、最终对象的顺序查验。
        setup(not component.is_symlink(), "Symbolic link in asset or configuration path")  # 已有链接和断链均拒绝。
    return Path(os.path.abspath(path))  # 规范化返回 Path，目标尚未创建也能得到预定位置。


# 用途　把配置键映射到清单目录和实际位置
# 参数　cfg 为配置字典，nt_dir、vendor_dir、rf_dir 应全有或全无
# 返回与影响　返回以清单相对目录为键、绝对 Path 为值的三项字典
# 上下游　config 或安装与加载入口 → model_dirs → 定位 NTv3 的 7 个文件、4 个源码文件及两份 RF 权重
# 例子与预期　默认布局下 model_dirs({})['models/rf'] 指向工程下的 models/rf，仅给 rf_dir 会报 11。
def model_dirs(cfg):  # 生成清单目录到实际模型位置的对应表。
    keys = MODEL_DIRS.keys() & cfg.keys()  # 仅关注三项模型目录设置，排除设备和批量等资源参数。
    setup(not keys or len(keys) == 3, "Set all three model directories or none")  # 要么整组指定，要么全部使用默认值。
    dirs = {}  # 逐次累积已经验过的路径，供后续判断目录重叠。
    for key, default in MODEL_DIRS.items():  # 依次处理权重与词表、配套源码、两个随机森林的位置。
        raw = str(cfg.get(key, default))  # 在路径规范化之前保留用户给出的原字符串，以便识别误填的网址。
        setup("://" not in raw and "?" not in raw and "#" not in raw,  # 禁止把网址、查询串或片段当作目录，以免它们进入回执。
              "Use local filesystem paths for model directories")  # 只提示需要本地路径，不回显可能含凭据的输入。
        value = Path(raw)  # 验过原文后再解释路径，保留工程内和外置两种部署。
        if not value.is_absolute():  # 对工程内的相对写法单独约束。
            setup(".." not in value.parts, "Model paths cannot escape project root")  # 相对路径不能通过上级目录跳出工程。
        path = safe_path(path_for(value))  # 按工程根解释相对值，再排除保留位置和链接。
        setup(path != ROOT and path.parent != path, "Invalid model directory")  # 根目录与整个工程都不能直接用来存一组模型。
        if ROOT in path.parents:  # 仅对工程内位置核对顶层用途。
            setup(path.relative_to(ROOT).parts[0] not in ("config", "tests", "scripts", "tools"),  # 取工程下第一级子目录，保护配置、测试、脚本与工具。
                  "Model directory overlaps project files")  # 拦截可能污染软件文件的布局。
        setup(not path.exists() or path.is_dir(), "Expected model directory")  # 新目录可以尚未创建，已有同名文件会引起冲突。
        setup(all(path != old and path not in old.parents and old not in path.parents  # 拒绝NTv3 模型、配套源码和 RF 权重目录指向同一处，或彼此为父子目录。
                  for old in dirs.values()), "Overlapping model directories")  # 与所有已接受的位置逐一比较。
        dirs[default] = path  # 即使使用自定义物理位置，索引键仍按清单相对目录填写。
    return dirs  # 后续可按模型文件在清单中的父路径定位。


# 回执和分发清单各有自己的版本号，二者同时为 2 只代表各自的格式。
RECEIPT_SCHEMA = 2  # 回执有独立的格式编号。旧格式即使同在此目录也不能直接沿用。
PART_BYTES = 1 << 30  # 每个标准卷取 2 的 30 次方字节，最后一卷另算。
REQUIREMENTS = "a4009a21f51dfd80ec8972e8a9aacc5f9fa08882736e3699cdaefa0f7df8c7d9"  # 依赖表按原字节核对，防止改动本地版本要求后误报兼容。
VENDOR_REVISION = "27682ed2f537a4c4fcc356b6b8201e7dfceca602"  # C 标明用户自备的四份同名文件应取自何处。
COMPUTE_REVISION = "0ecff3637f0d3ba5b686d1095083218157c2ca34"  # B 标明建立计算定义时的配套实现，不能用 C 覆写。
# 按以下固定分组汇报，不能依赖 JSON 的键顺序把两份清单按行拼接。
GROUPS = {  # 按目标分组固定登记次序，文件身份仍从资产表按路径取得。
    "ntv3": ("models/ntv3", ("config.json", "model.safetensors", "tokenizer_config.json",  # 第一组先登记模型配置和权重，再登记与之配套的分词配置。
                             "special_tokens_map.json", "vocab.json", "MODEL-LICENSE.md", "README.md")),  # 这七件包含上游说明与许可，缺少说明文件也不算齐全。
    "vendor": ("vendor/ntv3", ("__init__.py", "configuration_ntv3_pretrained.py",  # 第二组把用户提供的包入口和配置文件定位到 vendor 子目录。
                               "modeling_ntv3_pretrained.py", "tokenization_ntv3.py")),  # 模型实现和分词实现也须保持原名与原始字节。
    "rf": ("models/rf", ("stage1.joblib", "stage2.joblib")),  # 最后一组登记两份完整权重，传输的 22 卷不占最终条目。
}  # 阈值单独排在三组之前，因此回执共 1 + 7 + 4 + 2 项。


# 用途　不导入模型库，核对 Python 和运行包版本
# 参数　无参数，使用当前解释器及经摘要核对的 requirements.txt
# 返回与影响　返回实际版本字典和不匹配项列表，未安装的包版本记为 None
# 上下游　delivery → runtime_compatibility → 兼容性报告和登记判定
# 例子与预期　在缺少 joblib 的环境检查，实际版本为 None，列表含 joblib。仅缺 pytest 不影响运行核查。
def runtime_compatibility():  # 对比软件要求与当前解释器实际可见的发行包。
    """Inspect installed metadata without importing model libraries or opening a device."""  # 仅查包的安装信息，避免检查命令加载模型或初始化设备。
    path = safe_path(Path(__file__).resolve().parents[1] / "requirements.txt")  # 相对公共模块寻找同一工程的依赖文件，拒绝路径中的链接。
    pins = path.read_bytes()  # 只读取一次，下一步核对的就是将要解析的内容。
    setup(digest(pins) == REQUIREMENTS, "Unexpected dependency definitions")  # 依赖表变动时中止，不按新写入的版本自行放宽要求。
    mismatched = [] if sys.version_info[:2] == (3, 12) else ["python"]  # 运行环境限定 Python 3.12，实际补丁号另行记录。
    actual = {"python": platform.python_version()}  # 保存解释器完整版本，便于比较两次登记的环境。
    for line in pins.decode().splitlines():  # 每行对应一个固定版本的直接依赖。
        name, required = line.split("==")  # 取出发行名称和版本，例如 joblib 与 1.5.3。
        if name == "pytest":  # 测试框架只用于跑用例，不作为业务运行条件。
            continue  # 跳过该行，后面的运行依赖照常检查。
        try:  # 逐个包判断是否实际安装，允许一次列出多处不匹配。
            version = metadata.version(name)  # 按发行名称查元数据，名称可能不同于 Python 导入名。
        except metadata.PackageNotFoundError:  # 缺包也属于不兼容，不让整个检查丢掉其余结果。
            version = None  # 空值保留未安装的事实，不虚报版本。
        if version is None or version.partition("+")[0] != required:  # 比较基础版本；加号后的本地构建信息保留在实际记录里。
            mismatched.append(name)  # 只收集不兼容的包名，给出具体排查方向。
        actual[name] = version  # 对每个运行依赖保留完整实测版本或空值。
    return actual, mismatched  # 版本表和不匹配清单分别进入兼容性报告。


# 用途　把 RF 第二阶段的有序摘要展开成传输明细
# 参数　spec 是 multipart 对象，size 是最终整件字节数
# 返回与影响　返回含序号、文件名、长度和摘要的列表，规格无效则停止
# 上下游　delivery → _parts → 分卷获取与拼接
# 例子与预期　总长 22,864,832,025 字节时第 22 卷为 316,253,721 字节。仅给 21 个摘要会失败。
def _parts(spec, size):  # 根据完整第二阶段文件长度，把有序摘要展开成各卷检查条件。
    setup(isinstance(spec, dict) and set(spec) == {"file", "part_bytes", "sha256"}  # 只有文件名、标准卷长和有序摘要三个字段允许出现。
          and spec["file"] == "stage2.joblib" and type(spec["part_bytes"]) is int  # 核对整件名，卷长须为整数，不能用浮点数冒充。
          and spec["part_bytes"] == PART_BYTES and isinstance(spec["sha256"], list)  # 标准卷长按实现支持的值核对，摘要必须是数组。
          and len(spec["sha256"]) == 22 and 21 * PART_BYTES < size <= 22 * PART_BYTES,  # 22 卷中前 21 卷等长，余数必须落在 1 到一个标准卷之间。
          "Invalid RF assembly plan")  # 在发起请求前报告卷数、大小或结构矛盾。
    parts = []  # 准备保存按顺序生成的传输明细。
    for ordinal, checksum in enumerate(spec["sha256"], 1):  # 摘要数组首项对应 001 号卷，避免从零编号时错位。
        setup(isinstance(checksum, str) and re.fullmatch("[0-9a-f]{64}", checksum),  # 每项须是 64 位小写十六进制字符串。
              "Invalid RF part checksum")  # 错误摘要会失去逐卷核对依据，因此拒绝继续。
        parts.append(dict(ordinal=ordinal, name=f"stage2.joblib.part-{ordinal:03d}",  # 用三位序号还原原发行附件名，顺序也决定合并位置。
                          size_bytes=min(PART_BYTES, size - (ordinal - 1) * PART_BYTES),  # 对第 22 卷取整件扣去 21 个标准卷后剩下的 316253721 字节。
                          sha256=checksum))  # 让每个分卷随身带上自己对应的完整性依据。
    return parts  # 传输层按此顺序核卷，合并后还要再核整件。


# 用途　把三组来源与计算及资产定义逐项对应
# 参数　sources 是三组来源，spec 为计算契约，version 为模型版本字符串
# 返回与影响　通过时返回 None，固定修订或取件方式错误则报错
# 上下游　delivery → _sources → 按路径展开资产
# 例子与预期　把 vendor 的获取修订 C 改成计算修订 B 即报错，即便四个文件内容相同。
def _sources(sources, spec, version):  # 同时核对来源标识、固定版本与各自允许的获取方式。
    setup(isinstance(sources, dict) and set(sources) == set(GROUPS), "Invalid source keys")  # 来源由三个对象键定位，不能只按出现先后配对。
    setup(spec["encode"]["source"] == COMPUTE_REVISION, "Invalid computing revision")  # 原计算仍引用 B，分发文件里的 C 只负责确定四件源码的来源。
    expected = {  # 将本版接受的三种组合与读入的分发内容逐一比较。
        "ntv3": ("huggingface", "InstaDeepAI/NTv3_650M_pre", spec["encode"]["checkpoint"],  # 权重仓库引用计算定义中的固定 A，防止误选其他检查点。
                 "gated", "official_download"),  # 来源声明可供官方获取；当前安装器仍要求用户准备七件。
        "vendor": ("huggingface", "InstaDeepAI/ntv3_base_model", VENDOR_REVISION,  # 四份配套源码使用 C 修订，不把项目其他仓库的代码混入。
                   "gated", "user_provided"),  # 即使可访问上游，安装工具也不自动请求这四件。
        "rf": ("github", "chrisjack007/IncFinder_showcase", "v" + version,  # 两个 RF 权重对应原发行标签，标签前加字母 v。
               "public", "official_download"),  # 公开发行来源允许按需取 RF 文件，仍须校验字节。
    }  # 三个来源分别限定，任何一项错误都阻止混版。
    for name, values in expected.items():  # 按明确的来源键取预期值，允许输入对象的键顺序变化。
        source = sources[name]  # 只查看当前来源，不读取账户或用户许可材料。
        fields = ("kind", "repository", "tag" if name == "rf" else "revision", "access", "acquisition")  # 区分 GitHub 标签和 Hugging Face 固定修订。
        keys = {*fields, "license_ref"}  # 每组都要能追溯许可文本，不在此登记个人承诺。
        if name == "rf":  # 只有第二阶段 RF 需要分卷传输。
            keys.add("multipart")  # 将分卷表列为 RF 必填项，其他来源不能夹带。
        setup(isinstance(source, dict) and set(source) == keys  # 限定对象结构，挡住遗漏、额外字段和旧版个人审批字段。
              and tuple(source[k] for k in fields) == values  # 按固定字段序列逐项比较，不按 JSON 书写顺序猜含义。
              and isinstance(source["license_ref"], str) and source["license_ref"].startswith("https://"),  # 上游许可引用须为 HTTPS 文本地址，精确内容还受清单摘要保护。
              "Unexpected distribution source: " + name)  # 只报告已知来源键，便于定位哪个来源不一致。


# 用途　校验三份定义，在内存中建立按路径对应的取件计划
# 参数　inspection 默认为 False，纯检查时传 True 以便同时报告依赖不匹配
# 返回与影响　返回派生计划和工程内阈值项，不更改三份文件
# 上下游　安装、检查及加载前 → delivery → 兼容性、分卷和登记核对
# 例子与预期　检查时可从 plan["software_compat"]["mismatched"] 读到缺包名。正式安装在同处停止。
def delivery(*, inspection=False):  # 明确区分只读诊断与真正要登记、加载的调用。
    """Check raw pins before deriving a local, ordered acquisition plan by exact paths."""  # 先核文件本身，再将可信内容转换为本机计划。
    raw = safe_path(CFG / "model_delivery.json").read_bytes()  # 从当前工程读取分发原件并检查路径安全。
    setup(digest(raw) == DELIVERY, "Untrusted model_delivery.json")  # 任意字节变化都须匹配软件认可的摘要，不能只比较 JSON 含义。
    plan = strict_json(raw, unique_keys=True)  # 拒绝同名键，避免后出现的内容覆盖前一项。
    setup(isinstance(plan, dict) and set(plan) == {"schema", "assets_sha256", "contract_sha256", "sources"}  # 顶层只允许格式号、两个绑定摘要和来源对象。
          and type(plan["schema"]) is int and plan["schema"] == 2, "Unsupported delivery schema")  # 这里检查整数 2，不改变资产表或计算定义的格式号。
    base = safe_path(CFG / "assets.json").read_bytes()  # 读取本地资产表，后续按规范路径寻找唯一文件身份。
    definition = safe_path(CFG / "contract.json").read_bytes()  # 计算定义另行读取，保存训练与推理使用的修订依据。
    setup(digest(base) == MANIFEST == plan["assets_sha256"]  # 资产表原字节要同时匹配软件和分发清单的预期。
          and digest(definition) == plan["contract_sha256"], "Asset or contract identity changed")  # 两个绑定文件有任一项漂移都不生成可用计划。
    assets = strict_json(base, unique_keys=True)  # 拒绝资产定义中的重复键，再检查各路径是否唯一。
    spec = strict_json(definition, unique_keys=True)  # 计算定义也按相同原则严格解析。
    setup(type(assets["schema"]) is int and assets["schema"] == 1  # 资产表仍采用原整数格式 1。
          and spec["schema_version"] == "1" and assets["version"] == "0.5.0rc2"  # 契约接口号为字符串 1，模型版本由资产表直接给出。
          and spec["release"] == "v0.5.0rc2-linux.21"  # 核对计算基准对应的软件发行版本。
          and spec["encode"]["checkpoint"] == "5e6050bed864a5a8fb32481096bf555495316b31"  # 权重修订 A 必须与此计算基准绑定。
          and all(spec[k]["version"] == "1" for k in STAGES), "Incompatible installation definitions")  # 五个计算阶段各有自己的版本，旧清单不能决定是否兼容。
    _sources(plan["sources"], spec, assets["version"])  # 核实 A、C 和 RF 的来源，并交叉检查 B。
    inventory = {}  # 用完整相对路径作为唯一索引，不靠两个列表下标对应。
    for row in assets["files"]:  # 输入可以先列 RF，也可以先列权重和词表。
        setup(isinstance(row, dict) and set(row) == {"path", "size_bytes", "sha256"}  # 每条资产只以路径、大小和摘要描述。
              and isinstance(row["path"], str) and row["path"] not in inventory  # 遇到相同路径第二次出现时就停止，不覆盖第一条记录。
              and type(row["size_bytes"]) is int and row["size_bytes"] > 0  # 大小按正整数字节核，拒绝布尔值与无效长度。
              and isinstance(row["sha256"], str) and re.fullmatch("[0-9a-f]{64}", row["sha256"]),  # 核摘要的字符串类型和 SHA-256 书写格式。
              "Invalid or duplicate asset")  # 这一层发现结构错误时不进入复制或网络阶段。
        inventory[row["path"]] = row  # 保留这一项的完整身份供后续按路径查找。
    setup(len(inventory) == 14 and "config/thresholds.tsv" in inventory, "Invalid inventory count")  # NTv3 的 7 个模型及配套文件、4 个配套源码文件和 2 个 RF 权重之外还须有工程内阈值。
    files = []  # 组装传给安装器的有序明细，不回写公开清单。
    for source_id, (folder, names) in GROUPS.items():  # 固定先查七个模型文件，再查四份源码和两个权重。
        for name in names:  # 组内使用约定的文件顺序，保留原名。
            path = folder + "/" + name  # 拼成完整的资产键，例如 models/rf/stage2.joblib。
            setup(path in inventory, "Missing asset definition: " + path)  # 拒绝缺路径、路径别名及同数目的错件替换。
            entry = dict(inventory[path], source_id=source_id, source_path=name, assembly="single")  # 将原身份与传输所需的组名、文件名放在同一内存对象。
            if name == "stage2.joblib":  # 只有第二阶段权重需要从分卷拼接。
                parts = _parts(plan["sources"]["rf"]["multipart"], entry["size_bytes"])  # 用最终文件大小约束分卷数量和末卷长度。
                entry.update(assembly="concat", parts=parts)  # 该条目改用合并策略，保留整件摘要以便二次验证。
            files.append(entry)  # 每个最终文件仅占一次登记位置。
    # 下列动态值由计算定义和本机环境产生，不写回公开清单。
    runtime, mismatched = runtime_compatibility()  # 得到实际版本和不匹配列表，未导入模型库。
    setup(inspection or not mismatched, "Missing or incompatible dependencies: " + ", ".join(mismatched))  # 纯检查可继续显示文件完整性，安装或加载遇到不兼容时停止。
    compat = dict(release=spec["release"], schema_version=spec["schema_version"],  # 从计算定义取软件发行和接口版本，避免手工保留第二份数字。
                  stages={key: spec[key]["version"] for key in STAGES},  # 将各阶段版本纳入技术回执，便于发现阶段变更。
                  runtime=runtime, mismatched=mismatched)  # 登记当时的环境也参与后续一致性核对。
    return dict(plan, files=files, model_version=assets["version"],  # 返回内存计划，其中包含 NTv3 的 7 个模型及配套文件、4 个配套源码文件和 2 个 RF 权重及模型版本。
                software_compat=compat), inventory["config/thresholds.tsv"]  # 第二个返回值专供工程内阈值核对，写回执时放在首项。


# 用途　区分同一模型目录在不同工程和机器上的登记
# 参数　dirs 是NTv3 模型目录、配套源码目录与 RF 目录的路径映射
# 返回与影响　返回绑定主机、有效用户、工程、分发摘要和路径的摘要，不保存原始机器号
# 上下游　创建或复核回执 → layout_id → 登记匹配
# 例子与预期　两工程指向同一套模型时摘要不同，不能把一份成功回执复制给另一工程。
def layout_id(dirs):  # 把同一批文件的登记限定到本机、本用户和当前工程。
    """Scope receipts to this local user, host and project. Never store raw host identifiers."""  # 回执只存派生摘要，不单列原始机器标识或用户编号。
    machine = Path("/etc/machine-id").read_text(encoding="ascii").strip()  # 读取 Linux 机器标识用于比较登记环境，不进行联网认证。
    setup(re.fullmatch("[0-9a-f]{32}", machine) and int(machine, 16), "Missing machine identity")  # 缺少可靠的本机依据时停止，不能假定与别处相同。
    return signature(["incfinder-install-v2", machine, os.geteuid(), str(ROOT), ROOT.stat().st_ino,  # 工程所在路径相同但目录被替换时，inode 也会影响结果。
                      DELIVERY, {key: str(path) for key, path in dirs.items()}])  # 分发身份或模型位置变化都使旧布局摘要失效。


# 用途　核查模型目录内的对象名、文件类别和链接关系
# 参数　directory 是待检查位置，names 是允许的文件名集合，pending 控制是否接纳安装事务标记
# 返回与影响　返回 None，异常对象报 11，不负责检查文件是否齐备
# 上下游　目标或离线来源扫描 → validate_directory → 逐件核对内容
# 例子与预期　只允许 stage1.joblib 时若还出现 notes.txt 将被拒绝，空目录交给后续完整性检查。
def validate_directory(directory, names, *, pending=False):  # 在读取文件内容之前检查目录成员是否均属预期。
    safe_path(directory)  # 拒绝目录本身及父目录中的符号链接。
    if not directory.exists():  # 安装前目标可能尚不存在。
        return  # 目录创建和缺件判断由后续步骤负责。
    for path in directory.iterdir():  # 枚举已有目录下的直属成员。
        if path.name in names and (path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1):  # 只按白名单内的名称定位异常链接、多重硬链接或非普通文件。
            # 诊断只显示预期文件名，避免泄露无关文件。
            vendor = path.name in GROUPS["vendor"][1]  # 判断它是否属于必须原名提供的四件配套源码。
            label = "vendor/ntv3/" + path.name + " at " + VENDOR_REVISION if vendor else path.name  # 对源码补上目录和 C 修订，其他文件只报预期名称。
            raise Error(11, "Unsafe file: " + label)  # 终止校验，不把未知目录内容泄露到错误消息。
        if path.name in names:  # 安全且已列名的文件可进入后续大小与摘要检查。
            continue  # 已识别的资产无需再次按事务辅助对象判断。
        setup(not path.is_symlink(), "Linked object in model directory")  # 不允许通过链接访问目录之外的对象。
        if path.name == CACHE and path.is_dir():  # 给专用下载缓存子目录留出位置。
            continue  # 缓存由传输逻辑负责，不参与最终模型文件计数。
        setup(pending and path.name == PENDING and path.is_file() and path.stat().st_nlink == 1,  # 其余只允许显式接受的单链接事务标记。
              "Unknown object or incomplete model activation")  # 多余内容不予删除或覆盖，要求先解决冲突。


# 用途　标记安装位置在工程内还是包含外部路径
# 参数　dirs 为实际目录映射
# 返回与影响　返回 project 或 external
# 上下游　安装描述或请求复核 → deployment → 回执部署类型
# 例子与预期　若权重与源码在工程内而 RF 目录在工程外，结果为 external。
def deployment(dirs):  # 识别当前布局的部署类型。
    return "project" if all(ROOT in d.parents for d in dirs.values()) else "external"  # 三处都在工程内才标 project，只要一处在外就标 external。


# 用途　绑定一次安装的有效配置和来源选择
# 参数　record 为含布局、配置、来源、传输策略和分发摘要的字典
# 返回与影响　返回请求摘要，供尝试关联与残留标记检查
# 上下游　安装预检 → request_key → 回执与启用标记
# 例子与预期　仅更换 install_id 不改变摘要，指定不同 source_dir 会改变摘要。
def request_key(record):  # 为安装请求生成可复算标识。
    """Bind the selected configuration, destination layout and acquisition policy."""  # 将所用配置、目标和材料获取方式绑定在一起。
    fields = ("layout_id", "config_source", "config_sha256", "config_file",  # 前四项区分目录布局、配置选择、配置内容与配置位置。
              "source_dir", "transport", "delivery_sha256")  # 再记录指定来源目录、获取方式和固定分发摘要。
    return signature({field: record[field] for field in fields})  # 只对这些字段算摘要，重试时新编号和时间不会改变请求标识。


# 用途　仅按语法核验已记录的绝对路径
# 参数　value 为回执中的文件或目录路径文本
# 返回与影响　返回布尔值，不要求原路径仍在线
# 上下游　回执 → _valid_request → 路径字段判断
# 例子与预期　Linux 下 '/data/model' 合格，'/data/../model' 或 'model' 不合格。
def _record_path(value):  # 检查回执里保存的绝对路径文本。
    # 原离线介质可能已拔出，这里不访问旧位置。
    return (isinstance(value, str) and "\0" not in value and Path(value).is_absolute()  # 仅允许不含空字符的绝对路径字符串。
            and value == os.path.abspath(value))  # 必须已经规范化，排除冗余上级目录等歧义。


# 用途　避免将布尔值或负数视为字节计数
# 参数　value 是待检的 JSON 解码值
# 返回与影响　只对非负整数返回 True
# 上下游　空间、传输与单件记录 → _count → 一致性校验
# 例子与预期　_count(0) 为 True，_count(False) 和 _count(-1) 都为 False。
def _count(value):  # 检查字节计数的值和精确类型。
    return type(value) is int and value >= 0  # 排除负数与布尔值，0 可表示未复制。


# 用途　核对请求方式、配置和空间预算能否解释成功登记
# 参数　record 是安装回执对象，dirs 是三个实际目标目录的映射
# 返回与影响　返回布尔值，仅比对回执字段及本工程信息
# 上下游　valid_registration → _valid_request → 是否接受本次登记
# 例子与预期　transport 为 existing 而 offline_state 为 directory，或存在非零网络流量，均返回 False。
def _valid_request(record, dirs):  # 检查安装请求、实际传输量和配置来源是否自洽。
    if not {"source_dir", "config_file", "config_sha256"} <= record.keys():  # 允许部分字段取空值，但不可直接删掉字段。
        return False  # 缺少来源或配置依据无法判断请求是否完整。
    strategy = record.get("transport")  # 取出请求的获取方式。
    states = {"online": "absent", "offline": "directory", "existing": "bare"}  # 在线、指定离线来源和原地核验分别对应三态。
    if not isinstance(strategy, str) or strategy not in states or record.get("offline_state") != states[strategy]:  # 拒绝未知策略及与参数状态矛盾的记录。
        return False  # 例如写了 existing 却声明提供了离线目录。
    if strategy == "offline":  # 只有指定来源的离线导入才要求保存来源路径。
        if not _record_path(record["source_dir"]):  # 该路径必须是规范的绝对路径。
            return False  # 避免接受来源丢失或含糊的导入记录。
    elif record["source_dir"] is not None:  # 默认在线或裸离线都不应该指定来源目录。
        return False  # 拒绝多出的来源信息。
    source = record.get("config_source")  # 区分工程缺省、默认配置文件和显式文件。
    file, checksum = record["config_file"], record["config_sha256"]  # 核对配置时同时考虑存放路径与原始字节。
    if source == "defaults":  # 未读任何配置文件时采用内置布局。
        if file is not None or checksum is not None or any(d != ROOT / k for k, d in dirs.items()):  # 两项文件信息必须为空，目录应逐一位于默认位置。
            return False  # 防止自定义目标伪装成缺省配置。
    elif source in ("local", "explicit"):  # 读取配置文件的两种途径都需要可复查的文件身份。
        if not (_record_path(file) and isinstance(checksum, str) and re.fullmatch("[a-f0-9]{64}", checksum)):  # 要求规范路径及完整的小写十六进制 SHA-256 文本。
            return False  # 配置位置或摘要不合格即拒绝。
        if source == "local" and file != str(CFG / "local.json"):  # 自动选择的 local 必须来自本工程约定文件。
            return False  # 其他文件只能归入显式选择。
    else:  # 未识别的配置选择无法解释。
        return False  # 不自动按缺省值补救旧回执。
    network, copied = record.get("network_bytes"), record.get("copied_bytes")  # 取出本次网络流量及离线复制量。
    if not (_count(network) and _count(copied)  # 两者都必须是非负整数。
            and (strategy == "online" or network == 0)  # 两种离线途径的网络流量只能为零。
            and (strategy == "offline" or copied == 0)):  # 只有指定离线来源才可能产生导入字节。
        return False  # 防止登记的传输行为超出请求策略。
    space = record.get("space")  # 同一磁盘上不同目录共享空间预算。
    if not isinstance(space, dict) or not all(  # 空间记录须按设备组织成字典。
        device.isdecimal() and isinstance(data, dict)  # 设备编号由十进制数字表示，每项单独保存预算。
        and _count(data.get("required_bytes")) and _count(data.get("available_bytes"))  # 需求和可用量都以非负整数字节表示。
        and data["required_bytes"] <= data["available_bytes"]  # 需要的空间不应超过预检可用量。
        for device, data in space.items()  # 逐个文件系统判断，不用别处的余量抵扣。
    ):  # 只要一项格式错误或预算不足就不接受登记。
        return False  # 阻止不合理的成功记录进入业务加载路径。
    return (record.get("deployment") == deployment(dirs)  # 实际部署类型须与回执中的描述一致。
            and record.get("request_sha256") == request_key(record))  # 最后从所记字段重算请求摘要，检查绑定关系。


# 用途　核对 UTC 日期格式和起止次序
# 参数　record 为含 started_at、ended_at 的回执字典
# 返回与影响　两个时间有效且开始不晚于结束时返回 True
# 上下游　成功回执 → _valid_times → 登记判定
# 例子与预期　同一秒开始和结束可以通过，交换两个不同时刻造成结束早于开始则拒绝。
def _valid_times(record):  # 验证成功登记的起止时间是否可比较。
    fmt = "%Y-%m-%dT%H:%M:%SZ"  # 固定 UTC 到秒，末尾用 Z 标记时区。
    start, end = record.get("started_at"), record.get("ended_at")  # 读取开始、结束两个必填时间。
    try:  # 捕获不存在的日历日期或不合法格式。
        return (isinstance(start, str) and isinstance(end, str)  # 先拒绝缺值或数值时间戳。
                and datetime.strptime(start, fmt).strftime(fmt) == start  # 解析后恢复原格式，检查起点各位数均按约定填写。
                and datetime.strptime(end, fmt).strftime(fmt) == end and start <= end)  # 终点同样要规范，两个等长 UTC 文本可直接比较先后。
    except ValueError:  # 解析失败表明时间不能作为登记依据。
        return False  # 无效记录交给上层跳过。


# 用途　比较实测件、登记值和预期字节身份
# 参数　item 为整件或单卷的核验记录，expected 是对应清单条目
# 返回与影响　返回布尔值，检查记录本身，不重新读文件
# 上下游　_valid_item → _verified_bytes → 整件或分卷判定
# 例子与预期　即使大小同为 458 字节，实际摘要与阈值清单不同时仍返回 False。
def _verified_bytes(item, expected):  # 检查一项登记的实测值、登记值及清单值。
    return (isinstance(item, dict) and item.get("status") == "verified"  # 仅接受已完成核验的字典条目。
            and item.get("actual_sha256") == item.get("sha256") == expected["sha256"]  # 三份摘要必须完全一致。
            and _count(item.get("actual_bytes")) and _count(item.get("size_bytes"))  # 实测和登记的大小都要满足计数类型约束。
            and item["actual_bytes"] == item["size_bytes"] == expected["size_bytes"])  # 两个计数还必须同时等于清单的精确字节数。


# 用途　验证单件资产的来源、操作和分卷对应关系
# 参数　item 为回执条目，expected 为清单条目，strategy 为本次获取方式
# 返回与影响　按该项操作的条件返回布尔值
# 上下游　valid_registration → _valid_item → 全套资产判定
# 例子与预期　在线合并 stage2.joblib 必须逐卷核对 22 份记录。离线导入成品则不能把动作写成 merged。
def _valid_item(item, expected, strategy):  # 按传输方式审核单个登记条目。
    if not (_verified_bytes(item, expected) and item.get("path") == expected["path"]  # 先以大小和摘要核内容，再用相对路径核身份。
            and item.get("source_id") == expected.get("source_id", "project")):  # 工程内阈值没有外部来源，按 project 处理。
        return False  # 错位或缺失的条目不能参与成功登记。
    action = item.get("action")  # 根据实际行为检查附加条件。
    if action == "merged":  # 在线拼接的整件需要追查各分卷。
        parts = item.get("parts")  # 取出随最终权重登记的有序分卷记录。
        if (strategy != "online" or expected.get("assembly") != "concat"  # 仅在线取得且清单要求拼接的项目可用 merged。
                or not isinstance(parts, list) or len(parts) != len(expected["parts"])):  # 记录必须逐卷齐备，不能只记最终总大小。
            return False  # 方式、类型或数量不符就停止本项验证。
        return all(_verified_bytes(part, ref) and part.get("name") == ref["name"]  # 每卷都要对应正确的摘要、长度以及附件名。
                   and type(part.get("ordinal")) is int and part["ordinal"] == ref["ordinal"]  # 核对卷号及整数类型，避免顺序错配。
                   and _count(part.get("received_bytes")) and part["received_bytes"] == ref["size_bytes"]  # 每卷已取得的总字节数须等于该卷长度。
                   for part, ref in zip(parts, expected["parts"], strict=True))  # 按清单顺序严格一一对齐。
    if "parts" in item:  # 非拼接行为不允许附带分卷信息。
        return False  # 例如离线导入完整第二级权重不能声明在线拼接。
    if action == "reused":  # 直接复用已有合格件不要求实际传输。
        return True  # 上方内容、位置与来源条件通过即可。
    return "source_id" in expected and (  # 只有外部件能以导入或下载方式登记。
        (action == "imported" and strategy == "offline") or  # 来自指定离线目录的文件可以是整件导入。
        (action == "downloaded" and strategy == "online" and expected["assembly"] == "single"  # 仅在线请求可报告从网络取回一个未分卷文件。
         and expected["source_id"] == "rf")  # 本版自动下载限定在 RF，不能声称从网络取回自备源码。
    )  # 其余方式或未知操作均不能通过。


# 用途　判断某份成功回执是否可用作当前工程的登记
# 参数　record 为回执对象，identifier 为文件主名，dirs 为目标映射，plan 和 threshold 分别为分发定义与阈值项
# 返回与影响　返回布尔值，仍需在加载前检查真实文件
# 上下游　registered → valid_registration → 请求、资产与摘要核对
# 例子与预期　用旧格式的列表替换 licence 对象会返回 False，即使三类来源本身没变。
def valid_registration(record, identifier, dirs, plan, threshold):  # 判断一张回执是否完整记录了本工程的成功安装。
    if not isinstance(record, dict) or not (  # 逐项比对成功记录的基本结构。
        record.get("status") == "success" and record.get("activated") is True  # 成功状态与启用布尔值缺一不可。
        and record.get("phase") == "receipt" and "error" not in record and "recovery" not in record  # 最后阶段应为回执提交，不能同时出现失败或恢复提示。
        and type(record.get("schema")) is int and record["schema"] == RECEIPT_SCHEMA  # 登记有独立的回执格式号，旧版回执不能通过。
        and record.get("install_id") == identifier and _valid_times(record)  # 外部查找编号须匹配，时间也要有效。
        and record.get("layout_id") == layout_id(dirs)  # 校验本工程、清单与实际位置的组合摘要。
        and record.get("location") == {k: str(v) for k, v in dirs.items()}  # 还需逐一比对NTv3 模型目录、配套源码目录和 RF 目录的完整路径文本。
        and record.get("model_version") == plan["model_version"]  # 防止使用别的模型版本留下的登记。
        and record.get("software_version") == plan["software_compat"]["release"]  # 用计算定义中派生的软件版本核对登记。
        and record.get("compatibility") == plan["software_compat"]  # 兼容对象还包含模式和各阶段版本，不能只比较软件版本。
        and record.get("licence") == {"sources": plan["sources"]}  # licence 必须是包含三组来源映射的对象，旧式裸列表会被拒绝。
        and not plan["software_compat"]["mismatched"]  # 运行依赖不匹配时，即使文件完整也不能认定技术就绪。
        and record.get("access") == {  # 用实际网络字节和各来源允许的行为复核访问状态。
            "ntv3": "not_attempted", "vendor": "not_attempted",  # 模型和源码须自备，因此两组均不应发生网络请求。
            "rf": "success" if record.get("network_bytes") else "not_attempted"  # RF 也可能从本地复用，不能把未尝试标成成功访问。
        }  # 完整匹配三个键才接受这次登记记录。
        and record.get("assets_sha256") == MANIFEST and record.get("delivery_sha256") == DELIVERY  # 原资产定义及分发清单均要与软件预期一致。
        and record.get("contract_sha256") == plan["contract_sha256"]  # 确认计算规则也属于同一组定义。
        and isinstance(record.get("items"), list) and len(record["items"]) == 14  # 资产列表恰有一个阈值与十三个外部件。
        and _valid_request(record, dirs)  # 对照请求策略、配置路径及实际行为。
    ):  # 上述内容属于所有成功安装的共同前提。
        return False  # 任一条件不足便不采用这张回执。
    if "resumed_from" in record:  # 只有提供了恢复关系才检查旧尝试编号。
        prior = record["resumed_from"]  # 读取前一次尝试的标识。
        if not isinstance(prior, str) or prior == identifier or not re.fullmatch(  # 不接受将本次指向自身的恢复记录。
            r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", prior  # 旧编号须符合小写 UUID 文本形式。
        ):  # 只核编号形式和非自引用，不能由此推断旧尝试成功。
            return False  # 失真的关联使该记录不可用。
    copied = sum(spec["size_bytes"] for item, spec in zip(record["items"][1:], plan["files"])  # 跳过首项工程阈值，按清单大小求导入量。
                 if isinstance(item, dict) and item.get("action") == "imported")  # 只累计实际导入的外部件，不计复用和在线传输。
    actions = {item["action"] for item in record["items"]  # 取出每个文件的真实处理动作，准备核对网络用量。
               if isinstance(item, dict) and isinstance(item.get("action"), str)}  # 跳过格式不完整的动作，后面逐项校验仍会将其拒绝。
    if ("downloaded" in actions and not record["network_bytes"]  # 下载动作不能在零网络字节时成立。
            or record["network_bytes"] and not actions.intersection({"downloaded", "merged"})):  # 有网络流量时至少要有实际下载或分卷合并。
        return False  # 拒绝动作和流量互相矛盾的成功记录。
    return copied == record["copied_bytes"] and all(  # 统计值必须与总复制量吻合，随后审核各件。
        _valid_item(item, expected, record["transport"])  # 用本次传输策略检查每项记录。
        for item, expected in zip(record["items"], [threshold, *plan["files"]], strict=True)  # 阈值排第一，后续按固定分组顺序核对。
    )  # 全部对应才接受这张回执。


# 用途　在本工程查找与布局及可选标记一致的有效回执
# 参数　dirs 为实际目标映射，identifier 与 key 可分别限制安装编号和请求摘要
# 返回与影响　至少一份符合条件返回 True，未找到时返回 False
# 上下游　启用标记检查或加载入口 → registered → valid_registration
# 例子与预期　要求某个编号时，即使有另一张同布局的成功回执也不能替代。
def registered(dirs, identifier=None, key=None):  # 按工程布局查找可用的本地安装登记。
    import uuid  # 用标准 UUID 解析结果反查文件名是否规范。

    plan, threshold = delivery()  # 重新核对软件定义，不能仅依赖历史回执的自报内容。
    receipts = safe_path(ROOT / ".install" / "receipts", private=True)  # 每个工程只在自己的回执目录查找记录。
    for file in receipts.glob("*.json"):  # 只看已写出的 JSON 文件。
        try:  # 对单份回执的读取问题采用逐条拒绝。
            if identifier is not None and file.stem != identifier:  # 提供标记编号时只接受同次提交。
                continue  # 不能拿另一份成功回执替代它。
            if (file.is_symlink() or not file.is_file() or file.stat().st_nlink != 1  # 排除符号链接、非常规文件和共享硬链接。
                    or str(uuid.UUID(file.stem)) != file.stem):  # 文件主名还必须等于规范化后的 UUID。
                continue  # 不可信文件不进入解析流程。
            record = read_json(file, unique_keys=True)  # 拒绝重复 JSON 键，以免出现两套冲突值。
            if valid_registration(record, file.stem, dirs, plan, threshold) and (  # 比对文件名、软件版本、布局及所有资产记录。
                    key is None or record["request_sha256"] == key):  # 指定请求摘要时，还须与该次登记一致。
                return True  # 找到符合全部筛选条件的回执后即可结束。
        except (Error, OSError, ValueError, KeyError, TypeError):  # 遇到损坏或结构异常的旧回执，继续查找其他可信记录。
            continue  # 继续查其余允许的候选。
    return False  # 所有候选都未满足时返回否。


# 用途　防止只完成部分切换的材料被当作已登记
# 参数　dirs 是目录映射，retry_key 仅在安装重试时传原请求摘要
# 返回与影响　检查通过返回 None，未提交或冲突时报错，不清理现场
# 上下游　安装、检查和加载前 → check_markers → registered
# 例子与预期　若成功回执已落盘但标记尚存，只有匹配标记的编号和请求摘要才能通过只读检查。
def check_markers(dirs, *, retry_key=None):  # 只读检查与加载验证对应提交，原命令重试另核请求键。
    """Read only. An uncommitted marker must never fall back to a different receipt."""  # 有残留标记时只信其指定的那次提交。
    pending = None  # 尚未读到标记，后续以首个标记为比较基准。
    for folder in dirs.values():  # 三组目录属于同一套启用操作。
        path = folder / PENDING  # 每个目录可能各自留下同名标记。
        if not os.path.lexists(path):  # 用 lexists 识别断链，防止把它当作文件不存在。
            continue  # 无标记的目录不需要单独查提交。
        setup(not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1,  # 标记只允许是一份非链接的独立常规文件。
              "Unsafe activation marker")  # 类型不安全时拒绝检查或加载。
        marker = read_json(path, 11, 11, unique_keys=True)  # 格式或重复键错误统一作为设置错误处理。
        setup(isinstance(marker, dict) and set(marker) == {"install_id", "key"}  # 只接纳指定的两字段对象。
              and isinstance(marker["install_id"], str)  # 标记中的尝试编号必须是字符串。
              and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", marker["install_id"])  # 核对 UUID 文本的五段格式，不能接受任意文件名。
              and isinstance(marker["key"], str) and re.fullmatch("[a-f0-9]{64}", marker["key"])  # 请求摘要应为 64 位小写十六进制数。
              and (pending is None or marker == pending or marker["key"] == pending["key"] == retry_key),  # 多处标记应一致；重跑原请求还允许同一请求留下的前次尝试。
              "Inconsistent activation marker")  # 标记不一致时停止，不能冒用另一份成功记录。
        pending = marker  # 保留标记内容，供下一目录及最终验证使用。
    if pending is not None and retry_key is not None:  # 重试时尚未完成的提交可能没有成功回执。
        setup(pending["key"] == retry_key, "Unfinished activation; rerun the original command")  # 必须沿用相同请求才能接续处理，换来源或配置都不行。
    elif pending is not None:  # 检查和业务加载不能进入重试分支。
        setup(registered(dirs, pending["install_id"], pending["key"]), "Incomplete activation")  # 指定编号与请求摘要同时命中有效回执才放行，不改动文件。


# 用途　读取受固定摘要保护的资产目录
# 参数　无外部参数
# 返回与影响　文件说明列表
# 上下游　rules 或 verified_assets → 逐件检查
# 例子与预期　正常取到 14 项，改清单的空格也会被拒绝。
def asset_rows():  # 读取受固定摘要保护的资产目录。
    path = CFG / "assets.json"  # 文件名相对于工程配置目录。
    require(path.is_file() and sha(path) == MANIFEST, "Asset manifest mismatch", 11)  # 先校验清单本身。
    return read_json(path, 11, 11)["files"]  # 只取登记的各文件条目。


# 用途　在首次加载前核对技术登记、阈值及阶段文件
# 参数　cfg 为选定配置，stage 指编码或预测阶段
# 返回与影响　返回阶段资产路径映射，校验失败时中止加载
# 上下游　编码器或预测器 → verified_assets → 读取已核文件
# 例子与预期　encode 检查七件模型材料和四件源码。登记缺失时，即使这些文件都在也不能加载。
def verified_assets(cfg, stage):  # 只给下游加载器返回经核对的实际路径。
    try:  # 先核准整套环境是否可用，再验本阶段实际读取的文件。
        plan, threshold = delivery()  # 取得受信计划与独立阈值项，准备核本次用到的真实文件。
        dirs = model_dirs(cfg)  # 安装和运行按同一套规则定位NTv3 模型目录、配套源码目录和 RF 目录。
        path = safe_path(ROOT / threshold["path"])  # 编码和预测都先检查项目阈值的位置，不允许链接。
        setup(path.is_file() and path.stat().st_nlink == 1  # 要求存在且只有一个硬链接的普通文件。
              and path.stat().st_size == threshold["size_bytes"] and sha(path) == threshold["sha256"],  # 同时比较字节数与完整摘要，防止同长替换。
              "Project thresholds failed verification")  # 即使编码不直接使用分类阈值，也不接受漂移的计算定义。
        for name, folder in dirs.items():  # 检查三组目录的实际成员。
            names = {r["source_path"] for r in plan["files"] if str(Path(r["path"]).parent) == name}  # 从分发定义选取本组允许出现的文件名。
            validate_directory(folder, names, pending=True)  # 先准许看到启用标记，后续另验它所指的提交。
        check_markers(dirs)  # 排除未完成的启用，避免新旧资产混用。
        setup(registered(dirs), "First register this model layout with tools/model_install.py")  # 即使没有残留标记，也必须有本工程的有效登记。
    except (OSError, ValueError, KeyError, TypeError) as exc:  # 集中处理操作系统、解析和字段类型等异常。
        raise Error(11, "Cannot validate installation") from exc  # 统一按设置错误报告，并保留原异常供定位。
    result = {}  # 成功的资产逐项加入结果。
    for row in asset_rows():  # 按清单顺序核对本阶段需要的内容。
        rel = Path(row["path"])  # 保留清单原相对名。
        key = {  # 将逻辑分类投到本机路径键。
            "models/ntv3": "nt_dir",  # 编码权重与词表等七件。
            "vendor/ntv3": "vendor_dir",  # 与编码模型配套的四件源码。
            "models/rf": "rf_dir",  # 两级森林文件所在位置。
            "config": None,  # 阈值随本工程提供。
        }[str(rel.parent)]  # 按正式目录类别精确匹配。
        if (stage == "encode") != (key in ("nt_dir", "vendor_dir")):  # 按阶段分摊校验成本。
            continue  # 跳过本阶段不依赖的资产。
        if key:  # 权重与源码按已确定的模型目录定位。
            path = dirs[str(rel.parent)] / rel.name  # 原相对目录作键，保留资产清单中的文件名。
        else:  # 阈值不依赖外部模型根。
            path = safe_path(CFG / rel.name)  # 工程自带阈值也要检查路径组件。
        require(  # 大小和内容双重约束。
            path.is_file()  # 目标必须存在。
            and path.stat().st_size == row["size_bytes"]  # 先用大小排除明显不符。
            and sha(path) == row["sha256"],  # 尺寸相同仍要逐字节核摘要。
            f"Asset size or SHA-256 mismatch: {rel}",  # 错误信息保留正式逻辑名。
            11,  # 阻止在错误资产上开始推理。
        )  # 校验通过才登记。
        result[rel.name] = path  # 下游按文件名取真实路径。
    return result  # 该字典只覆盖调用阶段。


# 用途　检查各阶段及标签次序
# 参数　无外部参数
# 返回与影响　计算定义字典
# 上下游　基础配置 → 各模块共享
# 例子与预期　取 write.columns 长度应为 38，标签须与第 13 至 33 列同序。
def contract():  # 检查各阶段及标签次序。
    definitions = read_json(CFG / "contract.json", 11, 11)  # 固定计算定义只从工程读取。
    require(all(k in definitions for k in STAGES), "Missing stage definitions", 11)  # 五个阶段都要能找到规则。
    scores = definitions["predict"]["labels"]  # 取出预测所用列顺序。
    require(  # 防止矩阵第 j 列写入错误类别。
        len(scores) == 21 and scores == definitions["write"]["columns"][12:33],  # 零基切片覆盖第 13 至 33 列。
        "Inconsistent labels",  # 按列检查而非仅查集合。
        11,  # 冲突说明工程配置不完整。
    )  # 检查通过才能共用定义。
    return definitions  # 调用者只取所需阶段。


# 用途　按类别顺序读出阈值
# 参数　无外部参数
# 返回与影响　21 个浮点数组成的列表
# 上下游　rules 或判定 → 数值比较
# 例子与预期　把阈值文件换成同名异内容文件会报 11。
def thresholds():  # 按类别顺序读出阈值。
    file = CFG / "thresholds.tsv"  # 阈值跟随工程移动。
    row = next(v for v in asset_rows() if v["path"] == "config/thresholds.tsv")  # 用正式清单确定正确版本。
    require(file.is_file() and sha(file) == row["sha256"], "Threshold identity mismatch", 11)  # 内容不同立即停止。
    rows = list(table(file, ["model_key", "label_order", "label_name", "threshold"]))  # 只载入很小的判定表。
    require(  # 数值与预测列按位置配对。
        [r["label_name"] for r in rows] == contract()["predict"]["labels"], "Threshold order", 11  # 确保每一行类别名一致。
    )  # 禁止靠排序补救错配。
    return [float(r["threshold"]) for r in rows]  # 保留各标签自身的阈值。


# 用途　独立计算阶段依据
# 参数　无外部参数
# 返回与影响　五个阶段对应五个摘要
# 上下游　任务建立、复算或复查 → 阶段依赖
# 例子与预期　只查 rules()['write'] 得到 64 位摘要。
def rules():  # 独立计算阶段依据。
    definition = contract()  # 先核验阶段集合和列顺序。
    result = {}  # 逐阶段独立追踪版本。
    for stage in STAGES:  # 以真实依赖决定复用范围。
        relevant = {"spec": definition[stage], "interface": definition["schema_version"]}  # 每一步都受公共接口约束。
        if stage in ("encode", "predict"):  # 只有模型调用需要各自的资产身份。
            relevant["assets"] = [  # 将清单选定部分纳入签名。
                r for r in asset_rows() if (stage == "encode") == ("ntv3/" in r["path"])  # 编码与森林分别筛选。
            ]  # 更换另一阶段资产不应无端改变本阶段。
        if stage in ("aggregate", "write"):  # 摘要与写表解释相同标签序列。
            relevant["labels"] = definition["predict"]["labels"]  # 把列顺序变化视为规则变化。
        if stage == "aggregate":  # 全长计算还使用分类阈值。
            relevant["thresholds"] = thresholds()  # 保证按旧阈值产生的汇总不会误复用。
        result[stage] = signature(relevant)  # 把依赖对象压缩为可对照的摘要。
    return result  # 供准备、恢复和复算核对。


# 用途　记录实际解释器和包版本
# 参数　无外部参数
# 返回与影响　含版本或空值的字典
# 上下游　建立运行记录 → 回执
# 例子与预期　只查版本不会主动加载模型。
def versions():  # 记录实际解释器和包版本。
    info = {"python": platform.python_version(), "platform": platform.platform()}  # 记录解释器与操作系统。
    for pkg in (  # 查询安装元数据，避免加载模型。
        "numpy",  # 矩阵操作实现。
        "scipy",  # 科学计算运行库。
        "scikit-learn",  # 森林反序列化和推理环境。
        "torch",  # 张量与设备运算。
        "transformers",  # 模型接口依赖。
        "joblib",  # 模型文件装载。
        "tokenizers",  # 序列到词元转换实现。
        "safetensors",  # 权重容器库。
        "huggingface-hub",  # 本地模型资源依赖。
        "packaging",  # 版本与打包工具。
        "psutil",  # 进程指标采样。
    ):  # 每个分发包独立查版本。
        try:  # 缺包不影响其他版本记录。
            info[pkg] = metadata.version(pkg)  # 填入实际安装版本。
        except metadata.PackageNotFoundError:  # 显式标出环境信息缺失。
            info[pkg] = None  # 缺失不冒充已安装。
    return info  # 版本信息随回执交付。


# 用途　预先核算当前卷剩余空间
# 参数　path 指向拟写入卷上的现有路径。本工程传入已创建的暂存目录或复算目录，用 disk_usage 查询所在文件系统的可用字节数。required 是本次估算的所需字节数，只查询，不预占空间。
# 返回与影响　无返回值
# 上下游　复算或写矩阵 → 允许继续或拒绝
# 例子与预期　申请超过可用空间时进入资源错误分支。
def space(path, required):  # 预先核算当前卷剩余空间。
    require(shutil.disk_usage(path).free >= required, f"Need {required} bytes free", 31)  # 实际复制或写矩阵前先估容量。


# 用途　阻止读写者在一次替换中交错
# 参数　directory 为受保护目录，write 为是否独占
# 返回与影响　上下文管理器
# 上下游　dispatch → 锁内核验与修改 → 关闭描述符
# 例子与预期　同一练习目录已有写锁时再次请求读锁得到 40。
@contextmanager  # 允许调用者用 with 界定锁的寿命。
def lock(directory, write):  # 阻止读写者在一次替换中交错。
    """Lock the directory inode itself. Readers create no lock file."""  # 直接锁目录，不在结果中生成锁文件。
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)  # 要求打开的确实是目录。
    try:  # 无论业务是否成功都关闭句柄。
        try:  # 单独捕获已经占用的情况。
            fcntl.flock(fd, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)  # 多个读者可共享，写入独占且不排队。
        except BlockingIOError as exc:  # 遇冲突立即返回。
            raise Error(40, "Run in use: " + str(directory)) from exc  # 报告具体目录和占用退出码。
        yield  # 把受保护期间交给业务。
    finally:  # 异常路径也必须释放。
        os.close(fd)  # 关闭后其他进程可获取锁。


class Progress:  # 将展示和采样从计算逻辑中分离。
    """Resource samples are observational. Never fail a stage because a probe failed."""  # 观察失败不改变运算结果。

    # 用途　建立单次命令的计时和采样状态
    # 参数　self 为当前实例
    # 返回与影响　初始化进度实例
    # 上下游　入口 → 上下文 → 各阶段
    # 例子与预期　刚建立时计数为零，分母未知。
    def __init__(self):  # 建立单次命令的计时和采样状态。
        self.start = self.since = time.monotonic()  # 单调时间不会受系统校时干扰。
        self.prior = 0.0  # 恢复时再累加以前有效耗时。
        self.tty = sys.stderr.isatty()  # 区分交互和后台日志。
        self.last = self.start  # 从当前时刻限制刷新频率。
        self._guard = threading.RLock()  # 允许同一线程更新时再调用输出。
        self._samples = deque([(self.start, 0, 0)], maxlen=242)  # 固定容量以免长任务累积过多样本。
        self.rates = {}  # 逐阶段保存速度快照。
        self.bases = 0  # 初始未处理任何碱基。
        self.peaks = {}  # 保留采样峰值。
        self.recent = {}  # 另存最后一次采样。
        self.phase = "start"  # 首条消息尚未进入具体阶段。
        self.stop = threading.Event()  # 让等待中的采样线程能立即停。
        self.thread = threading.Thread(target=self._watch, daemon=True)  # 后台观察不阻挡主流程退出。
        self.count, self.total, self.detail = 0, None, ""  # 未知分母与零工作量分开。
        self.proc = None  # 进程观测器暂未启用。

    # 用途　初始化可选监控
    # 参数　self 为当前实例
    # 返回与影响　进度对象自身
    # 上下游　进入 with → 观察线程和业务调用
    # 例子与预期　缺少 psutil 时仍能得到对象，进程采样为空。
    def __enter__(self):  # 初始化可选监控。
        try:  # 即使监控库不可用也允许计算。
            import psutil  # 延迟引入可选采样模块。

            self.proc = psutil.Process()  # 绑定当前进程。
            self.proc.cpu_percent()  # 建立两次 CPU 读取的起点。
        except Exception:  # 忽略监控层自身失败。
            self.proc = None  # 标记进程信息未采集。
        self._sample()  # 启动时先采一次。
        self.thread.start()  # 后续采样异步进行。
        return self  # 业务循环使用同一个监控器。

    # 用途　独立收集进程和设备指标
    # 参数　self 为当前实例
    # 返回与影响　更新实例状态
    # 上下游　进入上下文或定时器 → 近期值和峰值
    # 例子与预期　设备工具失败时可保留已有 CPU 读数。
    def _sample(self):  # 独立收集进程和设备指标。
        vals = dict(  # 初始化这一轮读数。
            cpu_pct=None,  # 当前进程的 CPU 百分比。
            rss_MiB=None,  # 常驻内存，单位 MiB。
            gpu_pct=None,  # 首块设备整体利用率。
            vram_MiB=None,  # 设备级已占显存。
            allocated_MiB=None,  # 当前张量实际占用。
            reserved_MiB=None,  # 当前分配器保留量。
        )  # 空值代表采集不可用。
        try:  # 一个探测失败不能中断业务。
            if self.proc:  # 仅在进程对象就绪时取值。
                vals.update(  # 保存当前进程维度。
                    cpu_pct=self.proc.cpu_percent(),  # 使用相邻采样间隔。
                    rss_MiB=round(self.proc.memory_info().rss / 2**20, 1),  # 按二进制单位换算。
                )  # 不和整机内存混用。
            torch = sys.modules.get("torch")  # 检查现有模块，不为监控导入模型。
            if torch and torch.cuda.is_initialized():  # 已经初始化才读设备指标。
                vals.update(  # 这组指标属于本进程。
                    allocated_MiB=round(torch.cuda.memory_allocated() / 2**20, 1),  # 活跃张量占用量。
                    reserved_MiB=round(torch.cuda.memory_reserved() / 2**20, 1),  # 缓存分配器保留量。
                )  # 这两项不能替代整卡数值。
            command = [  # 用独立系统工具读设备指标。
                "nvidia-smi",  # 显卡厂商的查询程序。
                "--query-gpu=utilization.gpu,memory.used",  # 只取利用率和已用显存。
                "--format=csv,noheader,nounits",  # 避免标题和单位影响解析。
            ]  # 准备一次有时限的读取。
            fields = subprocess.check_output(  # 等待短查询结果。
                command, timeout=2, text=True, stderr=subprocess.DEVNULL  # 限制等待并隔离工具错误。
            ).splitlines()[0]  # 只保留首个设备行。
            usage, memory = fields.split(",")  # 拆出两个观测量。
            vals.update(gpu_pct=float(usage), vram_MiB=float(memory))  # 转换成可用于峰值比较的数。
        except Exception:  # 设备不可用时保留已经取得的指标。
            pass  # 其余字段继续为空。
        self.recent = vals  # 最新样本供下一条进度显示。
        self.peaks = {  # 为各指标维护最高观测值。
            k: max(v, self.peaks.get(k) or 0) if v is not None else self.peaks.get(k)  # 本次缺值不能把旧峰值清零。
            for k, v in vals.items()  # 各指标分别计算。
        }  # 这是采样峰值，不能保证捕捉瞬时尖峰。

    # 用途　周期采样且可提前结束
    # 参数　self 为当前实例
    # 返回与影响　停止事件后退出
    # 上下游　后台线程 → 读取指标 → 推送进度
    # 例子与预期　非终端按 5 秒采样，退出上下文可提前唤醒。
    def _watch(self):  # 周期采样且可提前结束。
        while not self.stop.wait(2 if self.tty else 5):  # 终端和后台分别间隔 2、5 秒。
            self._sample()  # 先取得最新资源读数。
            self.tick()  # 再检查是否到了输出时刻。

    # 用途　切换工作单位与分母
    # 参数　self 为当前实例，name 为名称，total 为本阶段总量，detail 为当前细节或明细
    # 返回与影响　更新当前阶段
    # 上下游　进入新阶段 → 重置计时 → emit
    # 例子与预期　从一级的 4 行切到二级 1 行时从 0/1 开始。
    def begin(self, name, total=None, detail=""):  # 切换工作单位与分母。
        with self._guard:  # 防止刷新线程读到切换一半的状态。
            self.since = time.monotonic()  # 单独记录该阶段起点。
            self.phase, self.total, self.count, self.detail = name, total, 0, detail  # 重置分母和计数。
            self.bases = 0  # 新阶段碱基量从零算。
            self._samples.clear()  # 移除上阶段不同单位的速度历史。
            self._samples.append((self.since, 0, 0))  # 保留起始样本用于差分。
            self.emit()  # 即使阶段很快，也留下开始记录。

    # 用途　登记最新完成量并限制刷新频率
    # 参数　self 为当前实例，count 为实际数量，detail 为当前细节或明细，bases 为已处理碱基数
    # 返回与影响　无返回值
    # 上下游　各业务循环或采样线程 → 速度窗口
    # 例子与预期　tick(2,bases=1790) 表示累计两行共 1790 bp。
    def tick(self, count=None, detail=None, bases=None):  # 登记最新完成量并限制刷新频率。
        with self._guard:  # 同步业务和采样线程。
            now = time.monotonic()  # 用单调时钟判断采样间隔。
            if count is not None:  # 后台观察可以不带新完成数。
                self.count = count  # 按累计量覆盖，不执行累加。
            if bases is not None:  # 仅实际计碱基阶段提供。
                self.bases = bases  # 保留目前累计碱基量。
            if detail is not None:  # 详情可独立更新。
                self.detail = detail  # 例如当前块的实际大小。
            if now - self._samples[-1][0] >= 0.25:  # 采样最短间隔四分之一秒。
                self._samples.append((now, self.count, self.bases))  # 将时刻与两个累计量作为整体。
            if now - self.last >= (1 if self.tty else 60):  # 终端最短一秒，后台常规一分钟。
                self.emit()  # 阶段首尾另有强制刷新。

    # 用途　估算近期速度和剩余时间
    # 参数　self 为当前实例，now 为单调时刻
    # 返回与影响　含窗口和速率的字典
    # 上下游　emit → 差分窗口 → 终端
    # 例子与预期　有中间采样时 10 秒完成 20 个，剩 10 个预计 5 秒。
    def _rates(self, now):  # 估算近期速度和剩余时间。
        # 若两次上报间隔比窗口还长，保留跨过窗口边缘的一个样本估算速度。
        while len(self._samples) > 1 and self._samples[1][0] <= now - 60:  # 保留一个跨越近一分钟起点的样本。
            self._samples.popleft()  # 逐个淘汰过旧的起点。
        start, done, bp = self._samples[0]  # 取窗口起始累计数。
        elapsed = now - start  # 计算实际覆盖的时间。
        rate = base_rate = eta = None  # 没有稳定样本先保留未知。
        if elapsed >= 0.05 and self.count > done:  # 时间过短或没有进展不计算。
            rate = (self.count - done) / elapsed  # 使用近期增量而非全程平均。
            if self.bases > bp:  # 只有处理过碱基时才估此速率。
                base_rate = (self.bases - bp) / elapsed  # 分子换成碱基增量。
            if self.total and (  # 需要已知正分母才能估剩余时间。
                self.count >= self.total or any(done < n < self.count for _, n, _ in self._samples)  # 至少有中间进度或已经完成。
            ):  # 排除只看到首个突发批次的情况。
                eta = max(0, self.total - self.count) / rate  # 剩余单位除以近期速率，不给负秒数。
        return {"interval_s": round(elapsed, 6), "rate": rate, "bp_per_s": base_rate, "eta_s": eta}  # 连同区间长度返回，便于解释变化。

    # 用途　将当前进度写到标准错误
    # 参数　self 为当前实例
    # 返回与影响　刷新输出并更新速度
    # 上下游　阶段或计时事件 → 终端与回执统计
    # 例子与预期　编码阶段同时显示单位和碱基吞吐，分母未知不推算 ETA。
    def emit(self):  # 将当前进度写到标准错误。
        with self._guard:  # 保证同一条日志使用同一快照。
            self.last = time.monotonic()  # 更新时间也用于刷新节奏。
            dt = self.last - self.since  # 仅统计当前阶段。
            n, total = self.count, self.total  # 读取已完成与应完成工作量。
            speed = self._rates(self.last)  # 以同一时刻估算近期速度。
            self.rates[self.phase] = dict(speed, done=n, total=total, bases=self.bases)  # 保留阶段最近一次有效观察。
            rate = "NA" if speed["rate"] is None else f"{speed['rate']:.2f}"  # 速率展示保留两位，不影响主表。
            eta = "NA" if speed["eta_s"] is None else f"{speed['eta_s']:.1f}s"  # 剩余秒数仅供人读。
            fields = f"rate={rate}/s"  # 通用计量按每秒完成数。
            if self.phase == "encode" or self.phase.startswith("predict.stage"):  # 模型阶段额外给碱基吞吐量。
                bp = "NA" if speed["bp_per_s"] is None else f"{speed['bp_per_s']:.2f}"  # 未观测到有效速度时留 NA。
                fields = f"units/s={rate} bp/s={bp}"  # 同时展示单位数和碱基数。
            stats = " ".join(f"{k}={v if v is not None else 'NA'}" for k, v in self.recent.items())  # 逐项呈现缺失和可用资源。
            print(  # 一条日志描述同一时刻。
                f"{utc()} INFO {self.phase} {n}/{total if total is not None else '?'} "  # 输出 UTC 时间、阶段和进度分母。
                f"stage={dt:.2f}s total={self.last - self.start:.2f}s "  # 区分本阶段和本进程用时。
                f"cumulative={self.prior + self.last - self.start:.2f}s "  # 将中断前有效时间纳入累计。
                f"{fields} window={speed['interval_s']:.2f}s ETA={eta} "  # 公开估计所依据的近期窗口。
                f"{self.detail} {stats} peak_rss_MiB={self.peaks.get('rss_MiB') or 'NA'}",  # 附实际批量和资源快照。
                file=sys.stderr,  # 避免污染标准输出的机器回执。
                flush=True,  # 重定向日志时及时可见。
            )  # 结束本次刷新。

    # 用途　整理此次运行的观测证据
    # 参数　self 为当前实例
    # 返回与影响　采样与计时字典
    # 上下游　阶段回执和总回执 → JSON
    # 例子与预期　后台运行 sample_period_s 为 5，峰值只是采样观察值。
    def metrics(self):  # 整理此次运行的观测证据。
        return {  # 将运行观测归入一份对象。
            "elapsed_s": round(time.monotonic() - self.start, 6),  # 计本次进程的有效时间。
            "current": self.recent,  # 最后一个资源样本。
            "recent_rates": self.rates.copy(),  # 复制阶段速率防止后续覆盖。
            "sampled_peak": self.peaks,  # 保留每项已观测最大值。
            "sample_period_s": 2 if self.tty else 5,  # 给出采样疏密以便解释峰值。
        }  # 由调用者决定写进哪份回执。

    # 用途　结束资源线程
    # 参数　self 为当前实例，args 为位置实参
    # 返回与影响　不吞掉业务异常
    # 上下游　离开 with → 命令退出
    # 例子与预期　即使业务抛错，也先通知线程退出并等它结束。
    def __exit__(self, *args):  # 结束资源线程。
        self.stop.set()  # 通知等待中的线程停止。
        self.thread.join()  # 等最后一次采样收尾。
