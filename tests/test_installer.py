"""Isolated miniature distributions. The real review pin and external assets stay untouched."""  # 在隔离小目录中模拟分发，真实资产和校验常量保持原样。
import itertools  # 组合配置选择、离线策略和检查标志。
import json  # 把测试用的清单字典编码成文件。
import os  # 控制权限、链接和文件描述符等底层条件。
import shutil  # 成组复制测试用配置与合成材料。
import subprocess  # 另起进程验证正式入口，隔离测试补丁。
import sys  # 选择当前解释器并定位工具模块。
import threading  # 让本地模拟下载服务与安装器并行。
from http.server import BaseHTTPRequestHandler, HTTPServer  # 在回环端口控制响应正文和续传区间。
from pathlib import Path  # 构造临时工程、来源和回执的相对路径。
from types import SimpleNamespace  # 将夹具内的目录、内容及更新函数一起交给用例。
from urllib.request import ProxyHandler, build_opener  # 指定测试连接策略，让请求直达本地服务。

import pytest  # 提供独立目录、参数组合、异常断言和自动还原的补丁。

import common as c  # 复用业务端实际的摘要和加载前校验。

ROOT = Path(__file__).resolve().parents[1]  # 从当前测试文件向上两层定位本版工程。
sys.path.insert(0, str(ROOT / "tools"))  # 优先从当前工程查找安装器及传输模块。
import model_install as mi  # 测试从安装入口到回执的完整处理过程。
import transfer  # 只替换网络边界，保留实际传输与校验流程。


# 用途　准备小型 JSON 测试文件
# 参数　path 为目标文件，value 为可序列化的测试值
# 返回与影响　无返回值，可改写临时文件
# 上下游　配置或故障用例 → 临时 JSON → 安装器读取
# 例子与预期　put(Path("demo.json"), {}) 写入空对象。
def put(path, value):  # 写入一份可随用例变化的 JSON 材料。
    path.parent.mkdir(parents=True, exist_ok=True)  # 即使配置放在多级子目录中也能独立建档。
    path.write_text(json.dumps(value), encoding="utf-8")  # 显式用 UTF-8 保存对象，随后可按实际文件字节计算摘要。


# 用途　对比测试树的内容及修改时间
# 参数　folder 为待检查的工程、来源或模型目录
# 返回与影响　返回相对路径到时间戳和摘要的映射
# 上下游　操作前取样 → 受测调用 → 操作后逐项比对
# 例子与预期　若一个文件只改了修改时间，前后快照也不相等。
def snapshot(folder):  # 把目录变化转换为可断言的字典。
    return {str(f.relative_to(folder)): (f.lstat().st_mtime_ns, c.sha(f) if not f.is_symlink() and f.is_file() else None)  # 目录和链接只记自身时间，普通文件另核字节，避免跟随链接。
            for f in folder.rglob("*")}  # 包含每一级子项，能发现意外创建的文件或目录。


# 用途　集中读取安装回执
# 参数　无参数，读取当前 c.ROOT 下的登记目录
# 返回与影响　返回 JSON 对象列表，不依赖目录枚举顺序
# 上下游　安装尝试 → records → 比较安装编号
# 例子与预期　首次运行前 records() 应为空列表。
def records():  # 读回本工程已留下的安装记录。
    return [c.read_json(p) for p in (c.ROOT / ".install/receipts").glob("*.json")]  # 只看回执目录下的 JSON，临时下载和业务回执不参与。


# 用途　验证预期退出状态并提取本次回执
# 参数　args 为命令参数，code 为期望返回码，默认 0
# 返回与影响　返回一份新增回执并打印紧凑记录
# 上下游　安装测试 → mi.main → 状态和回执断言
# 例子与预期　材料合格时 result("--offline") 返回已启用的登记。
def result(*args, code=0):  # 一次调用必须能对应到唯一新增的登记结果。
    before = {r["install_id"] for r in records()}  # 先记住旧编号，防止把历史成功误当成本次成功。
    assert mi.main(list(map(str, args))) == code  # 模拟命令行字符串，包括把 Path 转成文本。
    new = [r for r in records() if r["install_id"] not in before]  # 根据新增编号提取本次结果，无需依赖文件排列或时间。
    assert len(new) == 1  # 同一命令只能产生一份新回执。
    row = new[0]  # 后续检查直接读取这份回执中的字段。
    assert row["activated"] is (code == 0)  # 启用标志须为布尔值，且与成功退出一致。
    assert row["started_at"] <= row["ended_at"]  # 按相同 UTC 格式比对起止，防止结束早于开始。
    print("receipt", c.compact(row))  # 为批量验收输出一条可定位的 JSON 记录。
    return row  # 允许各场景继续核对策略、失败阶段及字节数。


# 用途　建立本机隔离的安装测试环境
# 参数　tmp_path 为独立临时目录，monkeypatch 管理临时替换
# 返回与影响　返回含 work、source、blobs、plan、assets 和 pin 的对象，结束后还原补丁
# 上下游　pytest → 微型清单与离线来源 → 各安装用例
# 例子与预期　tiny.source 下含 模拟 NTv3 的 7 个文件、4 个源码文件和 2 个 RF 权重，默认不允许联网。
@pytest.fixture  # 每项测试独享一套合成资产及可还原的运行条件。
def tiny(tmp_path, monkeypatch):  # 以极小字节串替代模型，保留正式清单的文件和分卷结构。
    work = tmp_path / "demo root"  # 带空格的目录名也要作为单一路径处理。
    source = tmp_path / "offline tree"  # 来源与目标分开，便于断言是否错误改写来源。
    work.mkdir()  # 模拟用户新建的工程目录。
    shutil.copytree(ROOT / "config", work / "config",  # 复制本版配置，使阈值和定义仍沿用原有文件。
                    ignore=shutil.ignore_patterns("local*.json", "shared*.json", "private*.json"))  # 排除用户路径或私有设置，使环境差异不干扰测试。
    monkeypatch.setattr(c, "ROOT", work)  # 将公共函数读取的项目根切换到临时工程。
    monkeypatch.setattr(c, "CFG", work / "config")  # 同时调整配置基准，避免一部分读取仍指向原工程。
    monkeypatch.chdir(tmp_path)  # 启动目录与工程根不同，便于检查相对路径解析。
    monkeypatch.setattr(transfer, "_open", lambda *a: pytest.fail("unexpected network request"))  # 未专门设置回环服务时，任何下载尝试都应使测试失败。
    manifest = c.read_json(c.CFG / "model_delivery.json")  # 保留三类来源和原 RF 卷次，用本地短串模拟每份文件。
    assets = c.read_json(c.CFG / "assets.json")  # 从资产表取相对路径，避免按分发对象的键序匹配。
    # 所有材料只含合成短串，仅 RF 的 23 个附件可交给回环服务。
    blobs = {}  # 按文件名保存将来可由本地服务返回的内容。
    multipart = manifest["sources"]["rf"]["multipart"]  # 只替换第二阶段权重的分卷尺寸和摘要序列。
    part_size = len(b"stage2.joblib.part-001") * 2  # 名称占 22 字节，常规卷用两份名称凑成 44 字节。
    monkeypatch.setattr(c, "PART_BYTES", part_size)  # 仅在此夹具内同步模拟卷长校验常量。
    multipart.update(part_bytes=part_size, sha256=[])  # 清空原摘要，为从第 1 卷顺序追加做准备。
    for row in assets["files"]:  # 每条资产记录按原路径分别构造。
        if row["path"] == "config/thresholds.tsv":  # 工程自带阈值不属于外部材料。
            continue  # 保留阈值的原字节和原摘要。
        path = source / row["path"]  # 在独立离线树内还原模型与源码目录布局。
        name = path.name  # 取最末段文件名识别两份 RF 和普通材料。
        body = ("test-only/" + name).encode()  # 普通文件用可辨认的名称生成唯一的小型内容。
        if name == multipart["file"]:  # 仅被分卷规则指定的整件需要逐段合成。
            body = b""  # 从空串开始按卷次拼接第二阶段权重替身。
            for ordinal in range(1, 23):  # 按照实际附件编号从 1 排到 22。
                part_name = f"{name}.part-{ordinal:03d}"  # 用三位编号关联请求文件名及摘要位置。
                chunk = part_name.encode() * (2 if ordinal < 22 else 1)  # 前 21 卷各 44 字节，末卷缩为 22 字节，合计 946 字节。
                blobs[part_name] = chunk  # 保留回环服务按附件名应答所需的内容。
                multipart["sha256"].append(c.digest(chunk))  # 用本卷的独立摘要核验完整接收，避免和整件混淆。
                body += chunk  # 累加形成最终目标的整件原始字节。
        elif name == "stage1.joblib":  # 第一阶段权重只有一个附件，另两类来源均不提供下载。
            blobs[name] = body  # 以原始名称登记单次响应内容。
        path.parent.mkdir(parents=True, exist_ok=True)  # 为三类外部资产分别备好子目录。
        path.write_bytes(body)  # 离线导入读取整件，分卷仅用于传输场景。
        row.update(size_bytes=len(body), sha256=c.digest(body))  # 记录离线整件的实际大小与摘要，便于对照网络合并结果。

    # 用途　刷新临时分发文件及其预期摘要
    # 参数　无显式参数，使用外层 assets、manifest 和 monkeypatch
    # 返回与影响　改写隔离工程的资产表、分发清单及进程内校验值
    # 上下游　测试修改 plan → pin → 深层字段检查
    # 例子与预期　tiny.pin() 后若映射仍不合法，安装应由内容检查拒绝。
    def pin():  # 让后续测试能有意修改某条规则并单独核其语义。
        put(c.CFG / "assets.json", assets)  # 把本例调整后的资产元数据写入隔离工程。
        manifest["assets_sha256"] = c.sha(c.CFG / "assets.json")  # 用落盘字节计算分发定义要引用的资产表摘要。
        monkeypatch.setattr(c, "MANIFEST", manifest["assets_sha256"])  # 同步临时核验基准，让测试能进入结构和内容检查。
        put(c.CFG / "model_delivery.json", manifest)  # 将当前字典保存为测试用分发定义。
        monkeypatch.setattr(c, "DELIVERY", c.sha(c.CFG / "model_delivery.json"))  # 同步重算预期摘要，让内容错误不被外层字节检查提前截住。

    pin()  # 初次完成模拟分发与运行资产的绑定。
    return SimpleNamespace(work=work, source=source, blobs=blobs, plan=manifest, assets=assets, pin=pin)  # 同时交出两份定义及重算入口，便于测试单独改变某条规则。


# 用途　模拟本机已有合格模型
# 参数　folder 为具有三目录布局的合成来源根
# 返回与影响　复制目录到临时工程，不生成安装记录
# 上下游　tiny.source → populate → 原地复用或检查
# 例子与预期　populate(tiny.source) 后可检验首次登记是否无需复制。
def populate(folder):  # 预置一整套尚无回执的文件。
    for rel in c.MODEL_DIRS.values():  # 从公共目录约定取得各类模型和源码的相对位置。
        shutil.copytree(folder / rel, c.ROOT / rel)  # 保留目录层级，模拟已有完整部署。


# 用途　验证编码与预测的加载前条件
# 参数　cfg 为可选配置字典，缺省使用工程目录
# 返回与影响　无返回值，仅核清单和登记，不运行模型
# 上下游　成功登记 → verified_assets → 两阶段资产计数
# 例子与预期　assert_active() 要求编码时核对 NTv3 的 7 个文件和 4 个源码文件，预测时核对 2 个 RF 权重及工程阈值。
def assert_active(cfg=None):  # 检查业务在实际载入前能否取得全套已核材料。
    assert len(c.verified_assets(cfg or {}, "encode")) == 11  # 编码端包括 7 件模型配套材料和 4 件实现源码。
    assert len(c.verified_assets(cfg or {}, "predict")) == 3  # 预测端还须计入工程阈值，与两个权重合计三件。


# 用途　验证命令合法性、字节流向和副作用
# 参数　tiny 提供模拟材料，explicit、offline、check 构成三维组合，capsys 捕获输出
# 返回与影响　无返回值，核查退出码、快照或安装回执
# 上下游　pytest 参数矩阵 → 入口解析 → 安装或只读分支
# 例子与预期　带目录离线与检查同时指定时退出 2，不产生新文件。
@pytest.mark.parametrize("explicit,offline,check", list(itertools.product(  # 将三个开关维度做笛卡尔积。
    (False, True), ("absent", "bare", "directory"), (False, True))))  # 显式配置两态乘离线三态再乘检查两态，共 12 格。
def test_matrix(tiny, explicit, offline, check, capsys):  # 读取终端诊断，区分只读未就绪和参数互斥。
    put(Path("settings.json"), {})  # 显式空配置也使用工程内默认的三目录。
    if offline != "directory" or check:  # 仅异址导入的正常安装场景需要空目标。
        populate(tiny.source)  # 其余场景已有文件，避免触发外部传输。
    args = ["--config", "settings.json"] if explicit else []  # 选择以命令启动目录为基准的配置文件。
    if offline != "absent":  # 未提供离线选项时保留默认策略。
        args += ["--offline"] + (["offline tree"] if offline == "directory" else [])  # 裸参数与携带来源目录要传不同数量的实参。
    source = snapshot(tiny.source)  # 记录来源树的初始时间和摘要。
    if check:  # 检查分支还要观察整个工程的写入。
        args += ["--check"]  # 为当前参数组合追加只读选项。
        old = snapshot(c.ROOT)  # 保存调用前目标树状态。
        if offline == "absent":  # 仅无离线参数的检查合法。
            assert mi.main(args) == 1  # 虽然文件已齐，尚未登记的纯检查仍须返回 1。
            report = capsys.readouterr().out  # 单独截取这一次只读调用的标准输出。
            assert "registration=unregistered" in report and "readiness=not_ready" in report  # 核对未登记与未就绪两个维度，避免只从退出码猜原因。
        else:  # 另两种离线形态均与检查冲突。
            with pytest.raises(SystemExit) as error:  # 参数校验失败直接退出，无安装回执可读。
                mi.main(args)  # 将互斥组合交给真实解析器。
            assert error.value.code == 2  # 核对参数错误的退出码。
        assert snapshot(c.ROOT) == old  # 未登记和参数冲突都不得改变工程快照。
    else:  # 非检查组合分别进入实际安装流程。
        receipt = result(*args)  # 提取新产生的安装回执。
        assert receipt["offline_state"] == offline  # 核对未指定、原地和目录三态。
        assert receipt["config_source"] == ("explicit" if explicit else "defaults")  # 区分显式指定空配置和完全使用默认值。
        assert receipt["transport"] == {"bare": "existing", "directory": "offline",  # 把原地与来源目录分别映射到复用和导入策略。
                                        "absent": "online"}[offline]  # 即使目标已齐，默认策略名称仍为在线。
        assert not receipt["network_bytes"]  # 三种策略在此材料下都无需联网。
        assert (receipt["copied_bytes"] > 0) == (offline == "directory")  # 只有异址且目标为空时应发生复制。
        assert len(receipt["items"]) == 14 and receipt["schema"] == 2  # 阈值加 13 个外部文件一共 14 项，另核回执自己的格式号。
        assert receipt["access"] == dict.fromkeys(("ntv3", "vendor", "rf"), "not_attempted")  # 这组本地材料下，三类来源都未实际发出网络请求。
        assert_active()  # 再从业务端核算两阶段的可用项数。
    assert source == snapshot(tiny.source)  # 无论参数组合如何，来源树必须原样保留。


# 用途　识别已不再需要的旧字段
# 参数　tiny 为临时环境，key 与 value 为本次错误字段及其值
# 返回与影响　无返回值，断言安装和加载前校验均拒绝
# 上下游　参数样本 → 修改模拟清单 → 安装与业务双重检查
# 例子与预期　在来源内写入 usage_status 即使值为 approved 也会触发格式错误。
@pytest.mark.parametrize("key,value", [  # 逐个向有效清单注入一项冗余字段。
    ("policy_version", 1), ("redistribute", False), ("files", []),  # 模拟过时的政策版本、再分发标志和重复文件表。
    ("software_compat", {}), ("source_mapping", {}), ("model_version", "test"),  # 检查兼容性、映射或模型版本被重复声明的情形。
    ("usage_policy", {}), ("source_id", "vendor"), ("usage_status", "approved"),  # 来源键已标明身份，旧政策及个人审批值也不能写入。
])  # 九个样例彼此独立，便于定位未被拒绝的键。
def test_reject_redundant_fields(tiny, key, value):  # 检查安装与业务加载两个入口对多余字段的处理。
    populate(tiny.source)  # 保证缺件不会影响此次判定。
    target = tiny.plan["sources"]["vendor"] if key in ("usage_policy", "source_id", "usage_status") else tiny.plan  # 区分来源内部字段与分发顶层字段的插入位置。
    target[key] = value  # 一次只改变一个键，保留原有合法字段。
    tiny.pin()  # 更新模拟定义及对应校验值。
    rec = result("--offline", code=1)  # 以原地复用排除网络失败的干扰。
    assert rec["phase"] == "setup" and not rec["activated"]  # 格式冲突必须在准备阶段停止，不能启用。
    with pytest.raises(c.Error):  # 即使文件存在，业务校验仍须抛出可识别的错误。
        c.verified_assets({}, "predict")  # 只调用预测前检查，不实际反序列化权重。


# 用途　阻止把个人许可信息写成程序配置
# 参数　tiny 为隔离工程，key 指定不应收取的配置项
# 返回与影响　无返回值，检查失败阶段及回执中是否泄漏模拟内容
# 上下游　模拟本机配置 → 安装入口 → 失败记录检查
# 例子与预期　若 local.json 额外包含 token，则停止准备且不把测试值写入回执。
@pytest.mark.parametrize("key", ["usage_evidence", "usage_status", "licence", "token", "accept_terms"])  # 以五种私密或确认字段验证本机配置的允许范围。
def test_no_private_confirmation_config(tiny, key):  # 验证错误配置既不能通过也不能泄漏输入值。
    populate(tiny.source)  # 先补齐模型替身，避免把文件缺失误认作配置拒绝。
    put(c.CFG / "local.json", {key: "not-for-registration"})  # 写入易检索的模拟值，未使用任何真实凭据。
    rec = result(code=1)  # 默认入口选择临时工程中的本机配置，预期失败。
    assert rec["phase"] == "setup" and "not-for-registration" not in c.compact(rec)  # 核对准备阶段拒绝，并在序列化回执中查找模拟值。


# 用途　核对解析阶段的退出与零写入
# 参数　tiny 隔离工程，args 为待解析参数列表
# 返回与影响　无返回值，比较前后快照及退出状态
# 上下游　参数 → 解析器 → SystemExit 与工程快照
# 例子与预期　短帮助退出 0，不支持的设备参数退出 2。
@pytest.mark.parametrize("args", [["--config"], ["--offline", ""], ["--config", ""],  # 测试缺参数及空字符串。
                                  ["--off"], ["--install"], ["--offline", "--offline"],  # 缩写、未提供的选项和重复离线参数也要覆盖。
                                  ["download"], ["--help"], ["-h"], ["--device", "cuda"]])  # 分别检验多余子命令、两种帮助和业务端参数。
def test_parse_no_writes(tiny, args):  # 确认帮助及参数错误不产生安装副作用。
    old = snapshot(c.ROOT)  # 先记录配置及其他文件的状态。
    with pytest.raises(SystemExit) as exit_info:  # 捕获解析器的进程退出请求。
        mi.main(args)  # 直接传入待测参数而不执行外层命令。
    assert exit_info.value.code == (0 if args[0] in ("-h", "--help") else 2)  # 帮助正常结束，其他所列输入均非法。
    assert old == snapshot(c.ROOT)  # 所有这些调用都应停在写入之前。


# 用途　检查显式配置优先级和无效路径拒绝
# 参数　tiny 提供相互独立的启动目录、工程根及来源
# 返回与影响　无返回值，验证安装和业务使用同一组目录
# 上下游　配置文件 → 安装位置 → 业务校验
# 例子与预期　本机只写一键时失败，显式配置三键齐全时成功。
def test_setup_paths_and_priority(tiny):  # 从实际路径验证整份配置的选择顺序。
    values = dict(nt_dir="models/local", vendor_dir="another/code", rf_dir="elsewhere/rf")  # 设置三处分散的工程相对路径。
    put(c.CFG / "local.json", {"nt_dir": "partial"})  # 故意留下不完整的本机默认配置。
    put(Path("relative.json"), values)  # 在启动目录保存完整的显式版本。
    result(code=1)  # 未指定文件时不能补拼残缺的目录键。
    rec = result("--config", "relative.json", "--offline", "offline tree")  # 显式配置取代本机配置，来源也相对启动目录。
    assert rec["location"]["models/rf"] == str(c.ROOT / values["rf_dir"])  # 核对配置值以工程根解析。
    args = mi.parse(["--config", "relative.json"])  # 业务检查沿用相同的配置选项。
    assert_active(c.config(args))  # 验证实际登记与运行时解析结果相同。
    put(c.CFG / "local.json", values)  # 修复本机文件，使其成为有效的默认选择。
    assert result("--offline")["config_source"] == "local"  # 省略指定文件后记录来源为本机配置。
    for invalid in ("absent", "relative.json"):  # 分别试验显式文件不存在和含未知键。
        put(Path("relative.json"), dict(values, extra=True))  # 向已存在的文件添加未支持字段。
        result("--config", invalid, code=1)  # 不允许退回有效的本机配置。
    Path("relative.json").write_text("{")  # 以截断的对象模拟 JSON 损坏。
    result("--config", "relative.json", code=1)  # 语法错误也须拒绝。
    for value in (None, "", True, "../escaped", "vendor/ntv3", "config"):  # 依次检查非法类型、空串、越界、目录重合和配置区冲突。
        put(Path("relative.json"), dict(values, vendor_dir="vendor/ntv3", nt_dir=value))  # 固定配套源码位置，仅更换目标模型目录。
        result("--config", "relative.json", code=1)  # 每次显式路径错误都应失败。


# 用途　确认同址自动原地复用
# 参数　tiny 为有完整材料的临时工程
# 返回与影响　无返回值，核对两次独立标识和文件状态
# 上下游　同址请求 → 裸离线 → 比较回执和模型树
# 例子与预期　连续两次登记都应复制 0 字节，编号不同。
def test_bare_and_same_destination(tiny):  # 比较同址导入与裸离线的实际写入。
    populate(tiny.source)  # 预置无登记的合成文件。
    old = snapshot(c.ROOT / "models")  # 保存目标模型目录下所有子项的状态。
    previous = result("--offline", tiny.work)  # 显式把已有工程根作为材料根。
    again = result("--offline")  # 省略来源目录，重新执行原地登记。
    assert previous["copied_bytes"] == again["copied_bytes"] == 0  # 均无须把同一文件复制到自身。
    assert previous["install_id"] != again["install_id"]  # 原地复用也要为每次尝试分配独立编号。
    assert snapshot(c.ROOT / "models") == old  # 不得改写已有模型树。
    assert_active()  # 两阶段仍能通过加载前检查。


# 用途　复用工程之外的一整套模型
# 参数　tiny 提供模拟外部树
# 返回与影响　无返回值，核对部署类型和外部树
# 上下游　本机配置 → 三种获取策略 → 共用同一目标
# 例子与预期　外部目录已齐时三次均无网络和复制字节。
def test_external_reuse(tiny):  # 验证外部目录只存材料，登记归当前工程。
    values = {k: str(tiny.source / v) for k, v in c.MODEL_DIRS.items()}  # 将三键分别指向来源根下的对应绝对路径。
    put(c.CFG / "local.json", values)  # 模拟用户在本机选择外置部署。
    old = snapshot(tiny.source)  # 记住外置文件的初始状态。
    for arg in ([], ["--offline"], ["--offline", tiny.source]):  # 按未指定、原地及同址三种方式登记。
        rec = result(*arg)  # 收集对应策略下的请求记录。
        assert rec["deployment"] == "external"  # 回执须标识外部部署。
        assert not rec["network_bytes"] and not rec["copied_bytes"]  # 只验证已有内容，避免额外传输。
    assert old == snapshot(tiny.source)  # 外置目录内也不应新增回执。
    assert_active(values)  # 加载前按外置配置复核。


# 用途　检测配置文件细微漂移
# 参数　tiny 为合成工程，name 指定被改动的文件名
# 返回与影响　无返回值，要求启动校验失败
# 上下游　文件字节变更 → 清单核验 → 拒绝导入
# 例子与预期　assets.json 末尾多一个空格也应失败。
@pytest.mark.parametrize("name", ["contract.json", "assets.json", "model_delivery.json", "thresholds.tsv"])  # 逐份覆盖三类定义和工程阈值。
def test_config_byte_identity(tiny, name):  # 验证文件身份依赖原始字节。
    path = c.CFG / name  # 仅改动临时配置区的指定文件。
    path.write_bytes(path.read_bytes() + b" ")  # 保持原内容，在末尾添加一个字节。
    assert result("--offline", tiny.source, code=1)["phase"] == "setup"  # 确保在读入离线材料前识别摘要变化。


# 用途　检测结构与定义冲突
# 参数　tiny 为隔离工程，mutation 决定故障类型
# 返回与影响　无返回值，所有故障均应止于配置阶段
# 上下游　模拟清单 → 固定新摘要 → 定义校验
# 例子与预期　即使重算分发摘要，把修订写成 main 仍会失败。
@pytest.mark.parametrize("mutation", ["revision", "order", "size", "path", "compat", "mapping", "schema"])  # 按修订、卷序、大小、路径、兼容性、映射和格式分别造错。
def test_wrong_definition(tiny, mutation):  # 外层摘要匹配时仍须检查字段之间的约束。
    plan = tiny.plan  # 取可修改的测试分发对象。
    if mutation == "revision":  # 测试固定版本的约束。
        plan["sources"]["vendor"]["revision"] = "main"  # 用可漂移分支替换配套源码的固定修订。
    if mutation == "order":  # 测试分卷与连接顺序的关系。
        plan["sources"]["rf"]["multipart"]["sha256"].pop(5)  # 移去索引 5 对应的第 6 卷摘要，使序列少一项。
    if mutation == "size":  # 核对常规卷长是否符合已知分卷规则。
        plan["sources"]["rf"]["multipart"]["part_bytes"] += 1  # 声明每卷多一个字节，检验长度冲突能否被识别。
    if mutation == "path":  # 测试目标路径是否越界。
        tiny.assets["files"][0]["path"] = "../x"  # 用上级路径模拟试图越过资产根的文件。
    if mutation == "compat":  # 测试版本是否适配既有计算阶段。
        tiny.assets["schema"] = 30  # 仅改变资产表格式号，检验分发定义对它的兼容检查。
    if mutation == "mapping":  # 核实配套源码的取得方式受独立约束。
        plan["sources"]["vendor"]["acquisition"] = "official_download"  # 误把用户自备改为官方自动下载，应拒绝这份定义。
    if mutation == "schema":  # 测试不支持的清单格式版本。
        plan["schema"] = 30  # 用当前实现不能解释的版本号。
    tiny.pin()  # 重新绑定外层摘要，确保能进入内容核验。
    assert result(code=1)["phase"] == "setup"  # 错误应在准备传输前被发现。


# 用途　验证离线材料及访问路径保护
# 参数　tiny 为微型分发，tmp_path 仅属本例，problem 为异常类型
# 返回与影响　无返回值，要求来源未改变且没有启用记录
# 上下游　受损测试树 → 离线导入 → 快照比对
# 例子与预期　将 stage1.joblib 换成同名目录，安装应退出 1。
@pytest.mark.parametrize("problem", ["missing", "broken", "link", "outside", "extra", "hardlink", "object"])  # 覆盖缺件、同长改写、链接、越界、额外对象及类型错误。
def test_offline_unsafe(tiny, tmp_path, problem):  # 观察安装器遇到异常文件树时是否安全停止。
    path = tiny.source / "models/rf/stage1.joblib"  # 选定模拟第一阶段权重。
    if problem == "missing":  # 制造来源缺件。
        path.unlink()  # 仅删除本例合成材料。
    elif problem == "broken":  # 测试只看长度无法识别的变化。
        path.write_bytes(b"!" * path.stat().st_size)  # 写入不同内容并保留原有字节数。
    elif problem == "link":  # 测试来源上的符号链接。
        path.unlink()  # 腾出测试文件名。
        path.symlink_to(tmp_path / "whatever")  # 将原路径变为悬空链接。
    elif problem == "outside":  # 测试目标父目录越界。
        (c.ROOT / "models").symlink_to(tiny.source / "models")  # 尝试让目标模型目录反指来源。
    elif problem == "extra":  # 测试未声明的额外文件。
        path.with_name("untracked").touch()  # 在受管目录旁添入陌生对象。
    elif problem == "hardlink":  # 测试两个名称共享同一底层文件。
        os.link(path, path.with_name("another"))  # 给模拟权重另建一个硬链接。
    else:  # 最后一种异常是对象类型不对。
        path.unlink()  # 移除原来的测试文件。
        path.mkdir()  # 用同名目录占据该路径。
    snap = snapshot(tiny.source)  # 故障布置完毕才记录导入前的状态。
    result("--offline", tiny.source, code=1)  # 对错误来源显式要求失败。
    assert snap == snapshot(tiny.source)  # 安装器不得自行修补来源。
    assert not any(r["activated"] for r in records())  # 任何异常都不能产生有效启用标志。


# 用途　保护被更换的目标文件
# 参数　tiny 提供正确来源及临时目标
# 返回与影响　无返回值，三种策略拒绝并保全目标
# 上下游　目标篡改 → 三次安装 → 只读检查
# 例子与预期　同长错误的 stage2.joblib 在检查时返回 1。
def test_foreign_target_preserved(tiny):  # 合格来源也不能授权覆写未知目标。
    populate(tiny.source)  # 先建立完整的目标副本。
    path = c.ROOT / "models/rf/stage2.joblib"  # 选择已部署的第二阶段权重。
    path.write_bytes(b"x" * path.stat().st_size)  # 模拟内容来源发生变化而字节数不变。
    old = snapshot(c.ROOT / "models")  # 记录应保留的现场。
    for args in ([], ["--offline"], ["--offline", tiny.source]):  # 从默认在线、原地核验和异址导入分别尝试。
        result(*args, code=1)  # 任何策略都不能默认覆盖冲突对象。
        assert snapshot(c.ROOT / "models") == old  # 失败后目标的内容与修改时间保持不变。
    assert mi.main(["--check"]) == 1  # 纯检查也必须报告现有文件不合格。


# 用途　验证磁盘空间不足的处理时机
# 参数　tiny 为临时材料，monkeypatch 控制空间查询结果
# 返回与影响　无返回值，要求目标未建立
# 上下游　空间查询 → 预检 → 拒绝导入
# 例子与预期　剩余 0 字节时记录 preflight 失败。
def test_quota(tiny, monkeypatch):  # 在复制前检查剩余空间。
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=0))  # 只模拟容量不足，不实际填满磁盘。
    assert result("--offline", tiny.source, code=1)["phase"] == "preflight"  # 确保在传输之前收到预检失败回执。
    assert not (c.ROOT / "models").exists()  # 不应产生半成品模型目录。


# 用途　检查真实清单常量和只读入口
# 参数　tmp_path 为隔离检查副本
# 返回与影响　无返回值，两个隔离子进程均应报告未就绪并退出 1
# 上下游　本工程清单 → 独立副本 → 纯检查
# 例子与预期　默认与显式示例配置都无法在空目标中找到已登记的文件。
def test_real_pins(tmp_path):  # 绕开模拟夹具，复核本工程实际分发定义。
    plan, threshold = c.delivery()  # 从本版固定清单中分别取分发定义与内置阈值。
    raw = c.read_json(c.CFG / "model_delivery.json")  # 另读精简的磁盘格式，与上一步展开的运行计划分开检查。
    assert set(raw) == {"schema", "assets_sha256", "contract_sha256", "sources"} and raw["schema"] == 2  # 精确核四个顶层键及分发格式号，防止多收旧字段。
    assert {k: v["acquisition"] for k, v in raw["sources"].items()} == {  # 按名称提取三类途径，不依赖来源对象的排列次序。
        "ntv3": "official_download", "vendor": "user_provided", "rf": "official_download",  # NTv3 标有官方途径但本版仍须自备，只有 RF 支持按需取件。
    }  # 明确要求来源集合完整，不能额外混入第四类。
    assert sum(r["size_bytes"] for r in plan["files"]) == 27355546503  # 外部文件字节总数来自清单，不读取模型本体。
    assert threshold["size_bytes"] == 458  # 阈值随源码提供，单独核对大小。
    stage = next(row for row in plan["files"] if row["assembly"] == "concat")  # 找出以顺序拼接生成的目标。
    assert len(stage["parts"]) == 22 and stage["size_bytes"] == 22864832025  # 区分下载的 22 卷和最终一个完整权重的长度。
    for name in ("requirements.txt", "tools/model_install.py", "tools/transfer.py", "scripts/common.py",  # 准备独立检查所需的依赖声明、安装器、传输和公共模块。
                 "config/contract.json", "config/model_delivery.json", "config/assets.json",  # 加入运行定义、分发定义及资产身份文件。
                 "config/local.example.json", "config/thresholds.tsv"):  # 同时带上示例配置与项目阈值。
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)  # 在每个副本位置补齐父目录。
        shutil.copyfile(ROOT / name, tmp_path / name)  # 使用当前工程原始文件，不依赖其他版本。
    before = snapshot(tmp_path)  # 在运行独立入口前取一次完整快照。
    for args in ([], ["--config", "config/local.example.json"]):  # 对默认设置与显式配置分别检查。
        bundle = subprocess.run([sys.executable, "-B", "tools/model_install.py", *args, "--check"],  # 沿用测试解释器，禁写字节码缓存并传入纯检查选项。
                                cwd=tmp_path, text=True, capture_output=True)  # 隔离工作目录，捕获文本输出以定位失败原因。
        assert bundle.returncode == 1  # 空工程无可用登记，预期报告尚未就绪。
        assert "readiness=not_ready" in bundle.stdout  # 确认命令给出技术状态，避免把程序异常误判为正确拒绝。
        assert before == snapshot(tmp_path)  # 两次都不得写入目录或回执。


# 用途　模拟可断点响应的 HTTP 来源
# 参数　tiny 提供按名称索引的模拟字节，monkeypatch 临时替换连接函数
# 返回与影响　向用例提供请求记录和故障开关，结束时关闭服务
# 上下游　下载请求 → 回环处理器 → 接收及续传检查
# 例子与预期　指定第 22 卷故障时服务只写出该卷前半段。
@pytest.fixture  # 只在需要真实本机传输的用例中启动服务。
def local(tiny, monkeypatch):  # 把网络故障限制在本机临时端口。
    for rel in ("models/ntv3", "vendor/ntv3"):  # NTv3 权重与配套源码在发请求前就应由用户备好。
        shutil.copytree(tiny.source / rel, tiny.work / rel)  # 仅把两类合成自备材料放入临时目标，留下两份 RF 空缺。
    state = SimpleNamespace(requests=[], fault=None)  # 请求列表记下偏移，初始无断流故障。

    class Handler(BaseHTTPRequestHandler):  # 让标准库负责解析请求，以下方法只处理测试响应。
        # 用途　关闭模拟服务的默认访问日志
        # 参数　self 为处理器，args 为服务器提供的日志参数
        # 返回与影响　无返回值，不向终端写默认日志
        # 上下游　请求处理 → log_message → 静默结束
        # 例子与预期　收到一次 GET 请求不会多打印访问行。
        def log_message(self, *args):  # 保持测试输出只包含需要核对的结果。
            pass  # 请求历史另存于 state.requests。

        # 用途　模拟整件下载、按偏移续传及意外中断
        # 参数　self 持有请求路径、头部和响应流
        # 返回与影响　记录请求并发送测试内容
        # 上下游　本地 GET → 选择字节范围 → 下载器
        # 例子与预期　末卷从偏移 11 开始续传时，回应 206 及余下 11 字节。
        def do_GET(self):  # 根据请求头生成完整或部分响应。
            name = self.path.rsplit("/", 1)[1]  # 只取末段名称以对应测试字节表。
            data = tiny.blobs[name]  # 获取该文件或分卷的完整内容。
            start = int(self.headers.get("Range", "bytes=0-")[6:-1])  # 从 bytes=N- 解析起点，首次请求默认为零。
            state.requests.append((name, start))  # 保存文件名和偏移量供事后核实。
            self.send_response(206 if start else 200)  # 根据偏移返回部分或完整响应码。
            self.send_header("Content-Length", str(len(data) - start))  # 声明完整剩余长度，使模拟短读可被识别。
            self.send_header("ETag", '"demo"')  # 提供稳定的实体标识以验证续传身份。
            if start:  # 只有续传才需写回区间头。
                self.send_header("Content-Range", f"bytes {start}-{len(data)-1}/{len(data)}")  # 响应尾端是含端点的最后一个字节编号。
            self.end_headers()  # 先发出头部，再按故障状态决定正文长度。
            if state.fault == name:  # 仅截断测试指定的文件。
                data = data[:len(data)//2]  # 让实际正文短于已声明长度。
            self.wfile.write(data[start:])  # 从请求的全局字节偏移开始发送。

    with HTTPServer(("127.0.0.1", 0), Handler) as server:  # 仅绑定回环地址，由系统分配空闲端口。
        worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)  # 后台服务以较短轮询间隔响应停止请求。
        worker.start()  # 先进入监听流程，再调用下载器。
        opener = build_opener(ProxyHandler({}))  # 禁用外部代理，保证请求只发往本机。
        # 用途　把测试下载连接转到本地模拟端口
        # 参数　url 为待请求对象地址，headers 为请求头
        # 返回与影响　返回可读取的本机响应对象
        # 上下游　transfer._open → loopback → Handler.do_GET
        # 例子与预期　末卷的请求会到达本机同名路径，Range 头不变。
        def loopback(url, headers):  # 重定向下载请求但保留续传相关头部。
            from urllib.request import Request  # 在测试连接函数内构建标准请求。
            base = "https://github.com/chrisjack007/IncFinder_showcase/releases/download/v0.5.0rc2/"  # 用原有发行标签构造 RF 附件应有的地址前缀。
            assert url.startswith(base) and url[len(base):] in tiny.blobs  # 只接受该前缀下已知的 RF 附件，其他地址不得访问回环服务。
            req = Request(f"http://127.0.0.1:{server.server_port}/" + url.rsplit("/", 1)[1],  # 只沿用资源名称，目标主机和端口取本地服务。
                          headers=headers)  # 传递原请求的范围与身份约束。
            return opener.open(req, timeout=4)  # 限制本地连接的等待时间。
        monkeypatch.setattr(transfer, "_open", loopback)  # 将默认禁止联网的测试替身改为本地请求。
        try:  # 保证用例失败时也能回收服务。
            yield state  # 把故障开关和请求历史交给当前测试。
        finally:  # 断言出错同样走关闭逻辑。
            server.shutdown()  # 通知服务停止接收请求。
            worker.join()  # 等待工作线程完全退出。


# 用途　验证回环断流和精确续传
# 参数　tiny 为合成分发，local 提供本地服务状态
# 返回与影响　无返回值，核对回执、请求和累计传输量
# 上下游　半卷中断 → 重跑原命令 → 零传输复用
# 例子与预期　第 22 卷发至一半时失败，第二次仅请求剩余半卷。
def test_loopback_resume(tiny, local):  # 让末卷停在一半，检查重跑的请求范围。
    local.fault = "stage2.joblib.part-022"  # 指定最终一卷制造短读。
    failure = result(code=1)  # 第一次传输应明确失败。
    assert failure["status"] == "partial"  # 将已取得部分材料与完全成功分开。
    parts = failure["items"][-1]["parts"]  # 末个目标保留逐卷接收记录。
    assert len(parts) == 22  # 本次需跟踪所有卷。
    assert all(x["status"] == "verified" for x in parts[:21])  # 已完成的前 21 卷均应通过摘要校验。
    assert parts[-1]["received_bytes"] == len(tiny.blobs[local.fault]) // 2  # 末卷有 22 字节，中断时仅收到 11 字节，回执应填实收量。
    assert not c.registered(c.model_dirs({}))  # 整组尚未登记完成，不得让业务端启用。
    local.requests.clear()  # 单独统计第二次请求。
    local.fault = None  # 恢复完整的回环响应。
    restored = result()  # 重复原来的无参命令。
    assert restored["resumed_from"] == failure["install_id"]  # 核实重跑与原中断任务的关联。
    assert local.requests == [("stage2.joblib.part-022", parts[-1]["received_bytes"])]  # 请求列表中只应出现末卷及已收到的偏移。
    assert restored["network_bytes"] + failure["network_bytes"] == sum(map(len, tiny.blobs.values()))  # 两次传输量相加应恰好覆盖所有模拟负载。
    assert len(restored["items"][-1]["parts"]) == 22  # 恢复后的回执也需完整列出各卷。
    assert restored["access"] == {"ntv3": "not_attempted", "vendor": "not_attempted", "rf": "success"}  # 只有 RF 完成实际传输，自备两类都不应出现访问成功记录。
    assert_active()  # 确认合并及登记完成后业务校验通过。
    assert result()["network_bytes"] == 0  # 第三次直接复用完整目标。


# 用途　按需修复传输缓存
# 参数　tiny 为模拟分发，local 跟踪回环请求
# 返回与影响　无返回值，只允许请求三个受影响的卷
# 上下游　末卷中断 → 篡改早期缓存 → 重跑
# 例子与预期　重跑仅请求第 3、11、22 卷。
def test_part_tamper_repair(tiny, local):  # 一次重试同时核对坏卷、缺卷和半卷。
    local.fault = "stage2.joblib.part-022"  # 令末卷未完全接收。
    result(code=1)  # 保留可供重试的前序卷。
    path = next(tiny.work.rglob("stage2.joblib.part-003"))  # 从临时工程定位已完成的第三卷。
    path.write_bytes(b"x" * path.stat().st_size)  # 模拟长度未变的缓存损坏。
    path.with_name("stage2.joblib.part-011").unlink()  # 再模拟第十一卷被移除。
    local.requests.clear()  # 清除初次传输的请求记录。
    local.fault = None  # 让原来的断流对象恢复正常。
    result()  # 按原样重跑默认安装。
    assert [n for n, _ in local.requests] == ["stage2.joblib.part-003",  # 检查第一项请求是否是同长损坏卷。
                                              "stage2.joblib.part-011", "stage2.joblib.part-022"]  # 缺失卷和中断卷也要重取，其他卷不得重传。
    assert_active()  # 确认修复后通过业务校验。


# 用途　验证合并后再次核对整件摘要
# 参数　tiny 提供合成资产，local 传输各卷
# 返回与影响　无返回值，拒绝发布错误的合并产物
# 上下游　合法分卷 → 目标汇总摘要冲突 → 中止安装
# 例子与预期　22 卷均 verified 但整件期望摘要被改写时，目标路径仍不存在。
def test_wrong_final_digest(tiny, local):  # 各卷通过并不能独自证明合并产物正确。
    path = "models/rf/stage2.joblib"  # 选择需要在 22 卷合并后再次校验的目标。
    row = next(r for r in tiny.assets["files"] if r["path"] == path)  # 按相对路径寻找整件资料，避免依赖资产表下标。
    row["sha256"] = "1" * 64  # 只篡改整件期望摘要，保留所有正确的分卷摘要。
    tiny.pin()  # 在临时工程同步外层摘要，使内部冲突成为唯一故障。
    rec = result(code=1)  # 合并后摘要不符应使安装返回失败。
    parts = rec["items"][-1]["parts"]  # 从回执末项取第二阶段逐卷记录。
    assert len(parts) == 22 and all(p["status"] == "verified" for p in parts)  # 证明 22 卷各自通过仍不能替代整件检查。
    assert not (tiny.work / path).exists()  # 合并结果不合格时，不能把文件放到正式目标。


# 用途　模拟回执写盘失败
# 参数　record 为原拟写出的回执对象
# 返回与影响　不返回记录，直接抛出 OSError
# 上下游　替换 save_receipt → 安装器错误处理
# 例子与预期　即便 record 表示成功也抛出模拟写入错误。
def fail_receipt(record):  # 在最后保存环节可控地制造异常。
    raise OSError("simulated write failure")  # 让测试无需真的耗尽磁盘就能检查保护行为。


# 用途　方案 C1，保护已在用的模型
# 参数　tiny 提供材料，monkeypatch 注入落盘失败
# 返回与影响　无返回值，要求旧材料及旧回执不变
# 上下游　首次登记 → 复用写入失败 → 旧登记复核
# 例子与预期　第二次退出 1，原模型仍可通过加载前校验。
def test_c1_reuse_failure(tiny, monkeypatch):  # 登记失败不能撤销有效的既有集合。
    populate(tiny.source)  # 建立已齐备的目标树。
    result("--offline")  # 获得一份真实的模拟成功回执。
    before = snapshot(c.ROOT / "models"), snapshot(c.ROOT / ".install/receipts")  # 同时记录模型内容与成功回执的状态。
    monkeypatch.setattr(mi, "save_receipt", fail_receipt)  # 使本次复用最终无法落账。
    assert mi.main(["--offline"]) == 1  # 命令应向调用者报告失败。
    assert before == (snapshot(c.ROOT / "models"), snapshot(c.ROOT / ".install/receipts"))  # 不允许删除旧记录或改写现有模型。
    assert_active()  # 用业务端检查旧有效性未丢失。


# 用途　方案 C2，保护无旧版本的首次安装
# 参数　tiny 为待导入材料，monkeypatch 模拟写回执失败
# 返回与影响　无返回值，保留文件但业务前置拒绝
# 上下游　离线首装 → 最后写入失败 → 编码前检查
# 例子与预期　能找到一个合成权重文件，成功回执仍为零份。
def test_c2_first_failure(tiny, monkeypatch):  # 未写出首次成功证明时，保留的文件不能自动启用。
    monkeypatch.setattr(mi, "save_receipt", fail_receipt)  # 从第一次安装起阻止回执写入。
    assert mi.main(["--offline", str(tiny.source)]) == 1  # 完整获取材料后仍需向用户报错。
    assert records() == []  # 无真实回执时不制造虚假记录。
    assert len(list(c.ROOT.rglob("model.safetensors"))) == 1  # 核实可恢复的字节未被直接丢弃。
    with pytest.raises(c.Error):  # 即使文件还在，也不能视作提交成功。
        c.verified_assets({}, "encode")  # 业务端在载入编码模型前拒绝。


# 用途　方案 C3，新位置失败时保全旧版本
# 参数　tiny 提供模拟资产，monkeypatch 控制更新故障
# 返回与影响　无返回值，仅旧布局可通过校验
# 上下游　旧登记 → 新目录提交失败 → 分别核验两个位置
# 例子与预期　next.json 指向失败版本，默认目录仍可用。
def test_c3_new_failure_previous_layout(tiny, monkeypatch):  # 切换到新部署前先确认旧目录可回退。
    populate(tiny.source)  # 在默认布局放置材料。
    result("--offline")  # 先完成旧版本登记。
    old = snapshot(c.ROOT / "models")  # 保留已启用模型的字节与时间基线。
    put(Path("next.json"), {k: "next/" + d for k, d in c.MODEL_DIRS.items()})  # 为NTv3 模型目录、配套源码目录和 RF 目录统一增加独立的 next 前缀。
    with monkeypatch.context() as patch:  # 只在更新新位置时注入故障。
        patch.setattr(mi, "save_receipt", fail_receipt)  # 阻止新登记最终保存。
        assert mi.main(["--offline", str(tiny.source), "--config", "next.json"]) == 1  # 以同一来源导入到新配置，预期更新失败。
    assert old == snapshot(c.ROOT / "models")  # 核对旧模型树不受此次更新影响。
    assert_active()  # 原布局仍具备有效的安装依据。
    with pytest.raises(c.Error):  # 新布局不能套用旧布局的成功回执。
        c.verified_assets(c.read_json(Path("next.json")), "encode")  # 按 next.json 单独检查编码资产。


# 用途　方案 C4，原命令恢复失败尝试
# 参数　tiny 为临时资产，local 记录传输，monkeypatch 控制首次失败
# 返回与影响　无返回值，核对恢复关系和新增传输量
# 上下游　本地下载 → 登记失败 → 原命令恢复
# 例子与预期　第一次请求 23 个 RF 附件，第二次复用已经校验的文件，不再请求。
def test_c4_original_retry(tiny, local, monkeypatch):  # 判断重跑能否复用写回执失败前已验证的文件。
    with monkeypatch.context() as patch:  # 让补丁在首次调用后自动撤销。
        patch.setattr(mi, "save_receipt", fail_receipt)  # 模拟所有文件已获取却写不出成功回执。
        assert mi.main([]) == 1  # 默认安装必须返回失败。
    previous = c.read_json(next((c.ROOT / ".install/work").glob("*.json")))  # 读取工作区中尚未结案的安装编号。
    assert len(local.requests) == 23  # 第一轮应取得第一阶段整件及第二阶段 22 卷。
    assert {name for name, _ in local.requests} == set(tiny.blobs)  # 对照全部模拟附件名，排除重复请求掩盖漏卷。
    local.requests.clear()  # 隔离重试阶段的请求记录。
    retry = result()  # 无须另给恢复参数。
    assert retry["resumed_from"] == previous["install_id"] != retry["install_id"]  # 新编号独立，同时指回此前中断的尝试。
    assert not local.requests and not retry["network_bytes"]  # 不发额外请求，也不记录虚构网络字节。
    assert_active()  # 本轮成功登记后应能用于业务检查。


# 用途　方案 C5，复用既有资产并复查加载时完整性
# 参数　tiny 提供旧式目录副本
# 返回与影响　无返回值，登记后同长改写仍应被检测
# 上下游　原地复用 → 内容变更 → 重新核查
# 例子与预期　将 __init__.py 改成同长错误内容，编码前检查应失败。
def test_c5_historical(tiny):  # 无历史回执的合法材料也能通过原地核验登记。
    populate(tiny.source)  # 模拟拷入的完整旧布局。
    assert not records()  # 确认不存在可借用的历史成功证明。
    assert result("--offline")["copied_bytes"] == 0  # 直接核验已有字节，不再复制。
    assert_active()  # 登记后先确保资产合格。
    path = c.ROOT / "vendor/ntv3/__init__.py"  # 挑选一件模拟的配套源码。
    path.write_bytes(b"x" * path.stat().st_size)  # 改动字节但保持长度。
    with pytest.raises(c.Error):  # 加载前仍必须检查实际文件。
        c.verified_assets({}, "encode")  # 编码阶段依赖这份配套源码。


# 用途　方案 C6，拦截失败后的替代登记路径
# 参数　tiny 为外部来源，monkeypatch 阻止首次保存
# 返回与影响　无返回值，拒绝裸离线、同址与缓存目录登记
# 上下游　失败首装 → 变换命令或路径 → 业务检查
# 例子与预期　指定暂存缓存为模型根仍不能登记为正式版本。
def test_c6_failed_candidate(tiny, monkeypatch):  # 确保未提交候选不能借改用路径绕过保护。
    with monkeypatch.context() as patch:  # 本次故障只持续到导入结束。
        patch.setattr(mi, "save_receipt", fail_receipt)  # 模拟合格候选的最后记录失败。
        assert mi.main(["--offline", str(tiny.source)]) == 1  # 首次安装应明确退出 1。
    result("--offline", code=1)  # 不得改用裸离线将候选当成旧资产。
    result("--offline", c.ROOT, code=1)  # 直接指定目标本身也不能规避。
    dirs = {k: str(next((c.ROOT / d / c.CACHE).iterdir())) for k, d in c.MODEL_DIRS.items()}  # 将各组目录指向工作缓存中的实际子目录。
    put(Path("staging.json"), dirs)  # 构造故意误指暂存区的配置。
    result("--config", "staging.json", "--offline", code=1)  # 通过显式配置登记缓存同样被拦截。
    with pytest.raises(c.Error):  # 禁止把该组目录交给业务使用。
        c.verified_assets(dirs, "predict")  # 从预测加载前验证这一限制。
    assert not c.registered(c.model_dirs({}))  # 默认布局也不应留下成功登记。


# 用途　方案 C7，区分只读诊断与正式登记
# 参数　tiny 提供临时工程，capsys 分次读取终端输出
# 返回与影响　无返回值，逐次检查诊断结果和零写入
# 上下游　缺件 → 补齐文件 → 原地登记，每个阶段都只读核查
# 例子与预期　登记前两次检查返回 1，原地登记后检查返回 0，只有登记操作写回执。
def test_c7_read_only(tiny, capsys):  # 用同一工程对照缺件、齐备未登记和登记后三种检查。
    for populated in (False, True):  # 先查空目标，再查只有文件而无登记的目标。
        if populated:  # 第二次检查之前才补齐材料。
            populate(tiny.source)  # 只复制文件，不触发安装回执写入。
        before = snapshot(c.ROOT)  # 每次检查前都重新取得现场。
        assert mi.main(["--check"]) == 1  # 两次均无有效登记，纯检查都应返回 1。
        report = capsys.readouterr().out  # 独立读取本轮检查结果。
        assert "registration=unregistered" in report and "readiness=not_ready" in report  # 区分文件是否齐全与登记、就绪两项判断。
        assert before == snapshot(c.ROOT)  # 无论是否符合条件，都不能改变工程。
        assert not records() and not c.registered(c.model_dirs({}))  # 纯检查不得创建回执，业务端也不能识别出有效登记。
    result("--offline")  # 显式原地核验并登记刚才备齐的文件。
    before = snapshot(c.ROOT)  # 以登记完成后的工程状态为新基准。
    capsys.readouterr()  # 清掉安装输出，保证下一个断言只读到检查结果。
    assert mi.main(["--check"]) == 0  # 文件与登记同时合格时，检查应返回 0。
    assert "registration=registered" in capsys.readouterr().out  # 终端应明确显示已有有效登记。
    assert before == snapshot(c.ROOT)  # 检查成功同样不能改动模型、标记或回执。


# 用途　验证异常退出后只能按原请求恢复
# 参数　tiny 提供独立目录，monkeypatch 替换保存函数
# 返回与影响　无返回值，子进程在发布回执前终止
# 上下游　子进程中断 → 防止绕过 → 原命令恢复
# 例子与预期　子进程退出 78 后检查失败，原来源导入重试成功。
def test_crash_recovery(tiny, monkeypatch):  # 在提交中间真实结束测试子进程。
    # 让进程在全部改名完成、成功回执尚未发布时退出。
    # 用途　模拟进程突然中止
    # 参数　record 为即将发布的安装回执
    # 返回与影响　子进程直接结束，不返回
    # 上下游　安装器 → crash → 父进程核退出码
    # 例子与预期　父进程应观测到状态 78。
    def crash(record):  # 将异常退出固定在写入回执的入口。
        os._exit(78)  # 跳过常规异常与清理路径。
    with monkeypatch.context() as patch:  # 让替换只在创建和等待子进程时生效。
        patch.setattr(mi, "save_receipt", crash)  # 在最终写回执处调用退出函数。
        pid = os.fork()  # 以独立子进程隔离强制退出。
        if not pid:  # 只有子进程进入导入路径。
            os._exit(mi.main(["--offline", str(tiny.source)]))  # 若未触发故障，退出码会暴露错误的中断位置。
        assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 78  # 父进程等待并核实预设的终止点。
    assert not records()  # 中断时不应有已发布回执。
    assert mi.main(["--check"]) == 1  # 残留标记要求只读检查拒绝。
    result("--offline", code=1)  # 不能把残留文件当作可直接登记的旧版。
    result("--offline", c.ROOT, code=1)  # 同址登记同样不允许。
    with pytest.raises(c.Error):  # 业务端也必须识别中断。
        c.verified_assets({}, "encode")  # 在进入模型载入前停止。
    restored = result("--offline", tiny.source)  # 恢复参数须与原始请求相同。
    assert restored["resumed_from"] != restored["install_id"]  # 本次登记应使用新编号并保留原编号。
    assert_active()  # 完整恢复之后两阶段均可通过。


# 用途　核验同一工程的安装互斥
# 参数　tiny 为独立工程与离线材料
# 返回与影响　无返回值，占用时失败，释放后可安装
# 上下游　持有互斥锁 → 并发尝试 → 释放后重试
# 例子与预期　锁内调用退出 1 且不写回执，锁外调用成功。
def test_lock(tiny):  # 模拟已有安装进程占用同一工程。
    with mi.exclusive(c.ROOT):  # 在测试中先占用工程写锁。
        assert mi.main(["--offline", str(tiny.source)]) == 1  # 第二个安装入口应立即失败。
    assert not records()  # 未获锁的尝试不得写新记录。
    result("--offline", tiny.source)  # 锁释放后原请求正常完成。


# 用途　检测不完整或已篡改的成功记录
# 参数　tiny 提供可完整登记的模型树
# 返回与影响　无返回值，各种破坏均须在载入前被拒绝
# 上下游　成功登记 → 改写单个字段 → 加载前校验
# 例子与预期　去掉 licence 后编码前失败，篡改末项摘要后预测前失败。
def test_bad_receipt(tiny):  # 核实回执必须同时具备结构和内容依据。
    populate(tiny.source)  # 放置完整的本机模拟资产。
    rec = result("--offline")  # 先建立有效记录供逐项对照。
    path = c.ROOT / ".install/receipts" / (rec["install_id"] + ".json")  # 按本次安装编号定位唯一回执。
    for key in ("items", "licence", "model_version", "location", "delivery_sha256", "activated", "access"):  # 逐个破坏登记结构、来源、版本、路径、摘要、启用或访问状态。
        put(path, {k: v for k, v in rec.items() if k != key})  # 每次都由完整原件生成只缺一个字段的副本。
        with pytest.raises(c.Error):  # 缺失任一必填项都无法证明成功。
            c.verified_assets({}, "encode")  # 选择编码前置来观察共同保护逻辑。
    rec["items"][-1]["actual_sha256"] = "0" * 64  # 恢复全部字段但伪造末件的实际摘要。
    put(path, rec)  # 把错误摘要保存到唯一回执。
    with pytest.raises(c.Error):  # 结构完整也不能豁免内容检查。
        c.verified_assets({}, "predict")  # 预测前检查仍须阻断。


# 用途　复用内容已完整的临时文件
# 参数　tiny 禁止网络，tmp_path 是临时文件目录
# 返回与影响　无返回值，完整临时件应恢复为目标
# 上下游　预置 .part → fetch → 读取目标
# 例子与预期　checkpoint.part 已具有正确摘要时，下载器不必联网。
def test_orphan_complete_file(tiny, tmp_path):  # 模拟下载写完却未完成最终改名的情况。
    body = b"complete-before-rename"  # 用短字节串代表完整载荷。
    path = tmp_path / "checkpoint"  # 指定最终文件路径。
    path.with_name("checkpoint.part").write_bytes(body)  # 将正确记录仅放在未完成名称下。
    transfer.fetch("https://huggingface.co/test/example", path,  # 调用真实下载逻辑，任何意外联网都会被夹具拦截。
                   {"size_bytes": len(body), "sha256": c.digest(body)}, {"network_bytes": 0})  # 根据长度和摘要识别本机已完整的内容。
    assert path.read_bytes() == body  # 核实最终文件与原载荷相同。


# 用途　验证标记写入失败及恢复
# 参数　tiny 为临时分发，monkeypatch 控制具体写入点
# 返回与影响　无返回值，失败后无登记，恢复后通过业务检查
# 上下游　写标记失败 → 无成功登记 → 重试
# 例子与预期　中断 PENDING 写入后，重新导入应成功。
def test_marker_failure(tiny, monkeypatch):  # 安装开始切换时也可能写不出保护标记。
    original = mi.atomic_record  # 保留原子写入函数供其他文件继续使用。

    # 用途　定位提交开始阶段的故障
    # 参数　path 为待写文件，data 为要保存的内容
    # 返回与影响　标记路径抛出 OSError，其他路径执行原写入
    # 上下游　atomic_record 临时替身 → 安装器故障处理
    # 例子与预期　写工作记录正常，写激活标记报错。
    def stop(path, data):  # 只在写保护标记时制造故障。
        if path.name == c.PENDING:  # 依据受管文件名限定故障范围。
            raise OSError("interrupted marker")  # 模拟未能建立切换保护。
        original(path, data)  # 其他流程继续使用正常的原子写入。

    with monkeypatch.context() as patch:  # 恢复测试前撤销替身。
        patch.setattr(mi, "atomic_record", stop)  # 只替换负责记录文件写入的入口。
        result("--offline", tiny.source, code=1)  # 要求安装命令明确报告失败。
    assert not c.registered(c.model_dirs({}))  # 不允许残留有效登记。
    result("--offline", tiny.source)  # 以相同路径重试离线导入。
    assert_active()  # 重新登记后验证业务可用性。


# 用途　区分提交成功和保护标记清理失败
# 参数　tiny 为隔离材料，monkeypatch 仅阻止删除标记
# 返回与影响　无返回值，检查仍通过，重试后清除标记
# 上下游　已提交 → 清场失败 → 只读检查 → 重试清理
# 例子与预期　登记有效时 --check 返回 0 且不清场，重跑后标记消失。
def test_after_commit(tiny, monkeypatch):  # 清场故障发生时，有效登记已经发布。
    original = Path.unlink  # 保留正常删除操作。

    # 用途　让提交后的保护标记留在现场
    # 参数　path 为待删除对象，args、kwargs 为原操作选项
    # 返回与影响　标记抛出 OSError，其他调用继续执行
    # 上下游　Path.unlink 替身 → 清场失败 → 复核回执
    # 例子与预期　删除 PENDING 时报错，不影响其他文件正常清理。
    def stop(path, *args, **kwargs):  # 在模拟清场中只截获标记文件的删除。
        if path.name == c.PENDING:  # 精确匹配标记名，保留回执的正常发布路径。
            raise OSError("cleanup pending")  # 模拟文件暂不能删除。
        original(path, *args, **kwargs)  # 转发其他删除操作及原参数。

    with monkeypatch.context() as patch:  # 故障只作用于首次清场。
        patch.setattr(Path, "unlink", stop)  # 将删除操作暂时交给故障函数。
        result("--offline", tiny.source)  # 清场问题不应推翻已经写出的成功记录。
    assert_active()  # 业务加载前能匹配到有效提交。
    state = snapshot(c.ROOT)  # 记录含残留标记的当前工程树。
    assert mi.main(["--check"]) == 0  # 纯检查按同一登记判断通过。
    assert state == snapshot(c.ROOT)  # 确认检查未擅自补做清理。
    result("--offline", tiny.source)  # 重新运行原请求完成清场。
    assert not list(tiny.work.rglob(c.PENDING))  # 工程内不再有待提交标记。
    assert_active()  # 清理后原业务仍可正常验收。


# 用途　拒绝不合法的来源与工程路径重叠
# 参数　tiny 提供分离的测试根和外部目录
# 返回与影响　无返回值，在写入任何记录前停止
# 上下游　目标重定向 → 工程根充当来源 → 保护快照
# 例子与预期　工程根与已配置的目标不同，作为导入源时退出 1。
def test_reject_source_overlap_before_writing(tiny):  # 防止回执写入被声明为只读的来源。
    put(c.CFG / "local.json", {k: str(tiny.source / v) for k, v in c.MODEL_DIRS.items()})  # 把全部目标目录移至工程之外。
    before = snapshot(tiny.work)  # 保留整个工程的调用前状态。
    assert mi.main(["--offline", str(tiny.work)]) == 1  # 将回执所在工程错误指定为待导入来源。
    assert snapshot(tiny.work) == before  # 预期连新回执目录都不创建。


# 用途　确认显式目录或配置错误不回退
# 参数　tiny 提供临时配置区
# 返回与影响　无返回值，三次调用均拒绝且不建模型树
# 上下游　错误路径或重复键 → 入口校验 → 中止
# 例子与预期　本机有空配置也不能掩盖显式文件中的重复 device。
def test_missing_dir_and_damaged_config(tiny):  # 把来源缺失和配置损坏分别作为明确错误处理。
    result("--offline", "no-such-directory", code=1)  # 缺失的离线根不能改走网络。
    put(c.CFG / "local.json", {})  # 先保留一份可被错误回退选中的本机配置。
    Path("bad.json").write_text('{"device":"cpu","device":"cuda"}')  # 写入两个相互矛盾的同名键。
    result("--config", "bad.json", code=1)  # 重复键不能按最后一个值悄悄生效。
    result("--config", "not-found", code=1)  # 显式配置不存在也禁止回退。
    assert not (tiny.work / "models").exists()  # 未有合法配置与来源，不应进入部署。


# 用途　识别登记后项目阈值的变化
# 参数　tiny 隔离配置及模型文件
# 返回与影响　无返回值，预测前拒绝被改写的阈值
# 上下游　登记成功 → 同长度改写 → 业务核验
# 例子与预期　仅改 thresholds.tsv 内容就应阻断预测。
def test_project_threshold_change_after_registration(tiny):  # 已登记的外部权重不能替代对工程阈值的检查。
    populate(tiny.source)  # 准备初始完整集合。
    result("--offline")  # 确认此时登记成功。
    path = c.CFG / "thresholds.tsv"  # 定位当前临时工程的阈值文件。
    path.write_bytes(b"!" * path.stat().st_size)  # 只改变字节内容，保留原长度。
    with pytest.raises(c.Error):  # 加载前必须检测到所依赖定义漂移。
        c.verified_assets({}, "predict")  # 预测使用该阈值，故检查预测入口。


# 用途　验证工程目录不可访问时的预检
# 参数　tiny 为隔离目录，monkeypatch 替换权限判断
# 返回与影响　无返回值，失败阶段须为 preflight
# 上下游　os.access → 预检 → 拒绝安装
# 例子与预期　仅对工程根返回无权限，离线导入即失败。
def test_no_permissions(tiny, monkeypatch):  # 权限不足应在动用文件前暴露。
    original = os.access  # 保存其他位置的正常权限判定。
    monkeypatch.setattr(os, "access", lambda path, mode: False if path == c.ROOT else original(path, mode))  # 仅令工程根的检查失败，不修改真实文件权限。
    assert result("--offline", tiny.source, code=1)["phase"] == "preflight"  # 确认错误发生在预检而非开始复制之后。


# 用途　核对缺失或空离线目录的处理
# 参数　tiny 禁止网络并提供可用材料
# 返回与影响　无返回值，错误请求拒绝，旧登记仍然有效
# 上下游　坏来源 → 合法原地复用 → 空来源拒绝
# 例子与预期　指定空目录失败后仍可通过原登记核验。
def test_incomplete_source_no_network(tiny):  # 已有合格目标时也不能忽略显式错误来源。
    result("--offline", "missing", code=1)  # 先在空目标下提供不存在的来源。
    populate(tiny.source)  # 再准备可直接复用的目标。
    rec = result("--offline")  # 以裸离线形式完成有效登记。
    assert rec["network_bytes"] == 0  # 原地复用不应发生网络传输。
    empty = Path("empty")  # 构造一个存在但不含资产的位置。
    empty.mkdir()  # 保证本次错误来自内容缺失而非路径不存在。
    result("--offline", empty, code=1)  # 已有完整目标也不能使空来源通过。
    assert_active()  # 上一次合法登记仍然有效。


# 用途　验证同一用户的工程外模型与工程内独立回执
# 参数　tiny 提供隔离的来源、目标和工程目录
# 返回与影响　无返回值，核对三种策略和只读检查
# 上下游　显式外部配置 → 导入及复用 → 业务检查
# 例子与预期　shared 目录存放合成资产，工程的安装回执不会放入 shared。
def test_same_user_external_scope(tiny):  # 核实同一用户把外部模型和工程回执分开放置。
    settings = {k: str(tiny.work.parent / "shared" / v) for k, v in c.MODEL_DIRS.items()}  # 将三类目标设为同一用户在工程外的私有目录。
    put(Path("shared.json"), settings)  # 保存测试用的显式配置。
    for extra in (["--offline", "offline tree"], ["--offline"], []):  # 依次导入、原地复用和按需在线检查。
        rec = result("--config", "shared.json", *extra)  # 三次都明确选择同一配置。
        assert rec["transport"] == ("offline" if len(extra) == 2 else "existing" if extra else "online")  # 核对记录的请求策略与原参数对应。
        assert rec["config_source"] == "explicit" and rec["deployment"] == "external"  # 使用外部部署并保留显式配置来源。
    assert mi.main(["--config", "shared.json", "--check"]) == 0  # 只读检查也须解析到同一组材料。
    assert_active(settings)  # 业务端以相同目录取得已核条目。
    assert not (tiny.work.parent / "shared" / ".install").exists()  # 工程专属回执不能写入外部模型根。


# 用途　区分新来源与原请求续传
# 参数　tiny 提供离线材料，monkeypatch 中断首次登记
# 返回与影响　无返回值，新请求重新复制且不指向上次编号
# 上下游　首次未登记 → 来源改名 → 独立导入
# 例子与预期　源目录改为 moved 后新回执不含 resumed_from。
def test_moved_source_no_spurious_resume(tiny, monkeypatch):  # 来源路径变更后，不能仅凭内容相同沿用恢复关系。
    with monkeypatch.context() as patch:  # 将故障限制到第一次请求。
        patch.setattr(mi, "save_receipt", fail_receipt)  # 让原请求在成功回执落地前中止。
        assert mi.main(["--offline", str(tiny.source)]) == 1  # 制造有暂存材料的失败现场。
    moved = tiny.source.rename("moved")  # 只改变模拟来源位置。
    rec = result("--offline", moved)  # 选择新的路径发起独立请求。
    assert "resumed_from" not in rec  # 来源身份不同，回执不能误认续装。
    assert rec["copied_bytes"] > 0  # 核对确实有新复制操作。


# 用途　保护安装记录目录的路径边界
# 参数　tiny 提供只读语义的离线来源
# 返回与影响　无返回值，入口失败，来源不变
# 上下游　伪造 .install 链接 → 安全检查 → 拒绝
# 例子与预期　.install 指向来源根时，调用退出 1。
def test_linked_receipts(tiny):  # 确保回执不会沿链接写入离线来源。
    before = snapshot(tiny.source)  # 保存来源内容和时间基线。
    (c.ROOT / ".install").symlink_to(tiny.source)  # 只在临时环境中制造记录目录的链接。
    assert mi.main(["--offline", str(tiny.source)]) == 1  # 不允许沿重定向路径创建安装记录。
    assert snapshot(tiny.source) == before  # 确认来源没有新增或变更文件。


# 用途　检查纠正权限后是否从独立尝试开始
# 参数　tiny 为微型来源，monkeypatch 模拟记录目录不可写
# 返回与影响　无返回值，第一次未登记，第二次无错误恢复关联
# 上下游　权限检查失败 → 权限恢复 → 重新导入
# 例子与预期　恢复权限后首个有效记录不含 resumed_from。
def test_rerun_after_permission_correction(tiny, monkeypatch):  # 回执目录无权限时无法建立可恢复的尝试。
    original = os.access  # 其他位置继续执行实际权限判断。
    with monkeypatch.context() as patch:  # 只在第一次尝试时拦截权限。
        patch.setattr(os, "access", lambda p, m: False if p.name == "receipts" else original(p, m))  # 模拟 receipts 目录无法访问。
        assert mi.main(["--offline", str(tiny.source)]) == 1  # 入口应报告没有完成安装。
        assert not records()  # 此时不能假造失败或成功回执。
    assert "resumed_from" not in result("--offline", tiny.source)  # 重试时没有可证明的前次工作编号。


# 用途　拒绝无法识别的来源平台
# 参数　tiny 为隔离工程，name 为三类来源之一
# 返回与影响　无返回值，验证拒绝阶段、传输量和模型目录
# 上下游　异常平台 → 三种安装策略 → 回执和目录状态
# 例子与预期　rf 的 kind 为 unknown 时，即使选择离线导入也会在准备阶段失败。
@pytest.mark.parametrize("name", ["ntv3", "vendor", "rf"])  # 分别选取权重、配套源码和随机森林来源。
def test_invalid_source_never_fetches(tiny, name):  # 检查未知来源类型会否被错误降级为联网或复制。
    tiny.plan["sources"][name]["kind"] = "unknown"  # 只改变本例选中来源的平台类型。
    tiny.pin()  # 保存更新后的模拟清单及摘要。
    for args in [[], ["--offline"], ["--offline", tiny.source]]:  # 覆盖在线、原地和指定目录三类策略。
        rec = result(*args, code=1)  # 所有策略都应先查出来源声明无效。
        assert rec["phase"] == "setup" and not rec["network_bytes"] and not rec["copied_bytes"]  # 在准备阶段拒绝，且传输与复制字节均为零。
        assert not (c.ROOT / "models").exists()  # 来源类型错误时不能创建模型目标。


# 用途　修订一，保留提前失败时的来源
# 参数　tiny 为隔离环境，monkeypatch 监视来源访问，phase 为故障点
# 返回与影响　无返回值，核对来源路径、零传输与来源保护
# 上下游　来源解析 → 前置失败 → 失败回执
# 例子与预期　显式配置不存在时，也应记录 offline tree 的绝对路径。
@pytest.mark.parametrize("phase", ["config", "threshold", "acquisition", "missing"])  # 在四个不同的失败点核对离线来源路径是否仍被记录。
def test_fix1_directory_before_failure(tiny, monkeypatch, phase):  # 能解析出的来源路径必须出现在对应失败回执中。
    options = ["--offline", "missing" if phase == "missing" else "offline tree"]  # 根据故障类型选择有效或不存在的离线路径。
    expected = str(Path(options[-1]).absolute())  # 按照命令启动目录独立求出预期绝对路径。
    if phase == "config":  # 测试配置文件丢失。
        options += ["--config", "absent.json"]  # 在已选来源后追加无效的显式文件。
    elif phase == "threshold":  # 测试项目阈值摘要变化。
        (c.CFG / "thresholds.tsv").write_bytes(b"broken")  # 仅改动隔离副本。
    elif phase == "acquisition":  # 选择清单来源获取方式错误的情形。
        tiny.plan["sources"]["vendor"]["acquisition"] = "official_download"  # 为自备源码指定非法自动获取方式，使检查在传输前失败。
        tiny.pin()  # 刷新分发文件使新状态可见。
    old = snapshot(tiny.source)  # 记录未被改动的离线树基线。
    if phase != "missing":  # 除来源缺失外，故障均早于来源完整性检查。
        monkeypatch.setattr(mi, "source_tree", lambda *a: pytest.fail("read source before preflight"))  # 若安装器越过故障提前检查来源，立即使测试失败。
    rec = result(*options, code=1)  # 执行早期失败并按编号读回记录。
    assert rec["offline_state"] == "directory" and rec["source_dir"] == expected  # 即使来源不存在，也应如实登记目录请求及路径。
    assert not rec["network_bytes"] and not rec["copied_bytes"]  # 已知地址不能等同于已获取材料。
    assert snapshot(tiny.source) == old  # 来源内容和修改时间应保持不变。


# 用途　修订一，核对无来源的另外两种策略
# 参数　tiny 为隔离工程，args 为待测策略
# 返回与影响　无返回值，记录三态中的正确状态和空来源
# 上下游　配置失败 → 回执三态校验
# 例子与预期　裸 --offline 失败后仍记 bare，source_dir 为 null。
@pytest.mark.parametrize("args", [[], ["--offline"]])  # 分别试验未给离线选项和仅给裸参数。
def test_fix1_other_states(tiny, args):  # 确保不凭空推断离线材料路径。
    rec = result(*args, "--config", "absent.json", code=1)  # 用同一种配置缺失故障对照两类请求。
    assert rec["offline_state"] == ("bare" if args else "absent")  # 区分裸离线与未提供选项。
    assert rec["source_dir"] is None  # 两种请求都没有显式的离线目录。


# 用途　修订二，验证许可和兼容信息的嵌套结构
# 参数　tiny 提供带来源定义的合成分发
# 返回与影响　无返回值，两个对象必须与清单相符
# 上下游　正常导入 → 回执字段 → 业务检查
# 例子与预期　licence.sources 应与分发清单的三来源对象完全一致。
def test_fix2_objects(tiny):  # 核对成功回执中两类对象的内容。
    rec = result("--offline", tiny.source)  # 先用有效离线树完成一次登记。
    assert rec["licence"] == {"sources": tiny.plan["sources"]}  # 核实许可依据对象按来源保留清单信息。
    assert rec["compatibility"] == c.delivery()[0]["software_compat"]  # 兼容信息与运行时展开的定义一致，无需清单重复声明。
    assert_active()  # 两类结构应可被业务端识别。


# 用途　修订二，阻止缺字段的回执放行
# 参数　tiny 为隔离分发，field 指定被删除的字段
# 返回与影响　无返回值，编码和预测两端都应拒绝
# 上下游　正常登记 → 删一字段 → 双阶段加载前检查
# 例子与预期　删除 ended_at 后，两端校验都应报错。
@pytest.mark.parametrize("field", [  # 逐个删除一个必要字段，确保每项都有独立验收。
    "started_at", "ended_at", "phase", "config_source", "config_file", "config_sha256",  # 覆盖时间顺序、结束阶段和配置选择证据。
    "deployment", "offline_state", "transport", "source_dir", "space", "network_bytes",  # 覆盖部署、离线三态、传输及空间记录。
    "copied_bytes", "licence", "compatibility", "location", "items", "layout_id",  # 覆盖实际复制量、许可、兼容性、目标及资产行。
])  # 共 18 项，每次从全新的完整记录开始。
def test_fix2_missing_field(tiny, field):  # 检查成功回执缺少必要证据的处理。
    rec = result("--offline", tiny.source)  # 先获取完整成功样本。
    assert_active()  # 排除初始材料本来就不合格的可能。
    del rec[field]  # 仅删除本例指定的键。
    put(c.ROOT / ".install/receipts" / (rec["install_id"] + ".json"), rec)  # 在该模拟编号下写回损坏的记录。
    with pytest.raises(c.Error):  # 第一处断言针对编码端。
        c.verified_assets({}, "encode")  # 在加载权重前发现缺证。
    with pytest.raises(c.Error):  # 再独立检查预测端。
        c.verified_assets({}, "predict")  # 两阶段不能采用不同的登记标准。


# 用途　修订二，验证成功记录内部一致性
# 参数　tiny 为合成材料，key 为字段，value 为矛盾值
# 返回与影响　无返回值，预测加载前检查失败
# 上下游　有效导入 → 换值 → 业务复核
# 例子与预期　离线请求报告 1 字节联网流量时拒绝。
@pytest.mark.parametrize("key,value", [  # 除缺失外，还需检查已存在但相互矛盾的字段。
    ("started_at", "not-utc"), ("started_at", "2026-04-31T00:00:00Z"),  # 测试错误的时间格式与不存在的日期。
    ("ended_at", "2000-01-01T00:00:00Z"), ("ended_at", "2035-01-01T00:00:00"),  # 覆盖结束早于开始及未标 UTC 的结束时间。
    ("phase", "preflight"), ("schema", True), ("config_source", "local"),  # 模拟阶段未完成、布尔值冒充整数版本和配置来源混淆。
    ("config_source", "other"), ("config_file", "/private/file"), ("config_sha256", "bad"),  # 测试未知来源、与默认选择冲突的路径及畸形摘要。
    ("deployment", "external"), ("transport", "existing"), ("transport", []),  # 模拟部署位置错误、策略冲突或错误的容器类型。
    ("offline_state", "bare"), ("source_dir", None), ("source_dir", "relative"),  # 显式目录策略不得记成原地、空路径或相对路径。
    ("source_dir", "/bad/../source"), ("space", []), ("space", {"1": {}}),  # 路径须规范，空间记录须包含完整的字节信息。
    ("network_bytes", 1), ("copied_bytes", -1), ("copied_bytes", True),  # 禁止离线联网、复制量为负或用布尔值表示字节。
    ("resumed_from", "not-an-id"), ("error", {"reason": "failed"}),  # 异常的恢复编号和成功回执中的失败信息都应拒绝。
])  # 各组只改变一项，便于定位未生效的校验。
def test_fix2_inconsistent_field(tiny, key, value):  # 字段存在也不代表内容可用。
    rec = result("--offline", tiny.source)  # 生成有效的目录导入回执。
    rec[key] = value  # 把当前测试值注入唯一指定的字段。
    put(c.ROOT / ".install/receipts" / (rec["install_id"] + ".json"), rec)  # 保留原回执文件名，隔离字段内容这一变量。
    with pytest.raises(c.Error):  # 业务端必须拒绝被写坏的凭据。
        c.verified_assets({}, "predict")  # 调用实际预测前置检查，无需载入模型。


# 用途　修订二，识别嵌套证据冲突
# 参数　tiny 提供清单，local 提供回环下载，corrupt 选择改动点
# 返回与影响　无返回值，损坏后的记录不可使用
# 上下游　回环安装 → 修改内层字段 → 编码前检查
# 例子与预期　末卷下载完成却把收到字节改成 0，必须拒绝。
@pytest.mark.parametrize("corrupt", ["licence", "parts", "action", "measured", "threshold"])  # 从许可容器、分卷数据和实际动作分别注入异常。
def test_fix2_nested(tiny, local, corrupt):  # 顶层状态即使仍为成功，也要复核下层字段。
    rec = result()  # 走完整回环路径，使逐卷记录可用。
    assert_active()  # 先核对未篡改的正例。
    if corrupt == "licence":  # 模拟丢失外层许可依据容器。
        rec["licence"] = tiny.plan["sources"]  # 将来源对象直接写入许可字段，造成缺少 sources 层级。
    elif corrupt == "parts":  # 测试已验证分卷的实测摘要。
        rec["items"][-1]["parts"][-1]["actual_sha256"] = "0" * 64  # 把最后一卷的摘要改成与声明不符的值。
    elif corrupt == "action":  # 测试获取动作与策略的关系。
        rec["items"][1]["action"] = "imported"  # 在线路径下虚报首个外部文件来自本地导入。
    elif corrupt == "measured":  # 测试末卷实际接收量。
        rec["items"][-1]["parts"][-1]["received_bytes"] = 0  # 让非空且成功的分卷报告零字节。
    else:  # 最后测试工程阈值的取得方式。
        rec["items"][0]["action"] = "downloaded"  # 工程内置文件不应显示来自网络。
    put(c.ROOT / ".install/receipts" / (rec["install_id"] + ".json"), rec)  # 将篡改后的内容保存到原记录位置。
    with pytest.raises(c.Error):  # 要求在验收登记时就发现矛盾。
        c.verified_assets({}, "encode")  # 即使选择编码阶段，也要核对共同登记的完整性。


# 用途　修订二，保护同一布局已有成功记录
# 参数　tiny 提供独立目标树及可移走的离线来源
# 返回与影响　无返回值，旧证明完整时业务仍有效
# 上下游　成功导入 → 源和配置移走 → 后续记录损坏
# 例子与预期　移走离线源后再损坏第二次登记，第一次有效记录仍可用。
def test_fix2_prior_record_is_history(tiny):  # 历史路径用于说明来源，已完成的登记无需继续读取旧介质。
    put(Path("earlier.json"), {"threads": 2})  # 准备不改变默认目录的显式配置。
    result("--config", "earlier.json", "--offline", tiny.source)  # 用该配置完成离线导入。
    Path("earlier.json").unlink()  # 模拟最初的配置文件已不在原位置。
    tiny.source.rename("source-moved")  # 模拟离线材料被移走。
    assert_active()  # 检查现有部署仍可用。
    # 相同目录下仍留有一份可独立核验的历史成功记录。
    rec = result("--offline")  # 按既有目录再登记一次。
    rec.pop("ended_at")  # 破坏第二条记录的必要时间信息。
    put(c.ROOT / ".install/receipts" / (rec["install_id"] + ".json"), rec)  # 仅覆盖第二条模拟记录，保留首次成功。
    assert_active()  # 没有待提交标记时，仍可采用第一份完整记录。


# 用途　修订三，拒绝非完整离线目录
# 参数　tiny 为模拟材料，complete 指目标是否完整，damage 控制来源错误
# 返回与影响　无返回值，检查预检、零传输及旧登记保护
# 上下游　先登记 → 损坏来源 → 异址导入拒绝
# 例子与预期　目标齐全时若来源词表同长改写，也应在预检失败。
@pytest.mark.parametrize("complete", [True, False])  # 对目标已齐和目标尚缺一件两种情况分别验证。
@pytest.mark.parametrize("damage", ["one_empty", "missing_group", "missing", "same_length"])  # 与四类错误来源组合，共八例。
def test_fix3_full_source_required(tiny, complete, damage):  # 即使某件目标不需复制，仍须核对其来源。
    populate(tiny.source)  # 先建立一套与来源分开的目标材料。
    good = result("--offline")  # 获取旧版合格登记备查。
    if not complete:  # 部分已有的组合仅缺一个目标。
        (c.ROOT / "models/rf/stage2.joblib").unlink()  # 移除第二阶段权重副本，其他目标仍齐全。
    if damage == "one_empty":  # 第一类错误为只有单个空子目录的来源。
        empty = Path("incomplete")  # 指定额外的残缺来源根。
        (empty / "models/ntv3").mkdir(parents=True)  # 只创建模型子目录，不提供任何必需文件。
        origin = empty  # 把空树选作本次命令的来源。
    else:  # 其他三类错误从完整来源构造。
        origin = tiny.source  # 选择原有合成树。
        original = origin / "models/ntv3/vocab.json"  # 定位目标仍有合格副本的词表。
        if damage == "missing_group":  # 测试三组目录之一完全缺失。
            (origin / "vendor/ntv3").rename(origin / "vendor/other")  # 通过改名使配套源码组无法按约定位置找到。
        elif damage == "missing":  # 测试只有一个文件缺失。
            original.unlink()  # 只移除来源端词表。
        else:  # 最后测试长度没变但内容已错。
            original.write_bytes(b"!" * original.stat().st_size)  # 用同长度字节覆盖来源，要求检出摘要不符。
    receipt = c.ROOT / ".install/receipts" / (good["install_id"] + ".json")  # 用旧安装编号找到应受保护的记录。
    prior = snapshot(origin), snapshot(c.ROOT / "models"), snapshot(c.ROOT / "vendor"), c.sha(receipt)  # 同时保存来源、两类目标子树和旧回执摘要。
    rec = result("--offline", origin, code=1)  # 显式请求从坏来源导入，不能凭目标现状判成功。
    assert rec["phase"] == "preflight"  # 传输前的完整性检查必须使其停止。
    assert not rec["copied_bytes"] and not rec["network_bytes"]  # 不复制也不回退联网。
    assert prior == (snapshot(origin), snapshot(c.ROOT / "models"), snapshot(c.ROOT / "vendor"),  # 逐一对照来源端及目标端两棵子树。
                     c.sha(receipt))  # 原始成功登记文件也不能被改写。
    if complete:  # 只在目标依然完整时检查旧登记能否沿用。
        assert_active()  # 对已有完整目标，失败的导入不会撤销旧登记。


# 用途　修订三，完整核验后按需复制
# 参数　tiny 为完整来源，complete 控制目标，monkeypatch 记录检查路径
# 返回与影响　无返回值，核对来源覆盖和有效复制字节
# 上下游　观察文件检查 → 异址导入 → 目标复核
# 例子与预期　目标齐全时检查所有 NTv3 的 7 个模型及配套文件、4 个配套源码文件和 2 个 RF 权重，复制量仍为 0。
@pytest.mark.parametrize("complete", [True, False])  # 分别设置目标无缺件和只缺末件。
def test_fix3_full_source_selective_copy(tiny, complete, monkeypatch):  # 核验读取范围与实际复制量各自符合要求。
    populate(tiny.source)  # 预置完整目标。
    old = snapshot(tiny.source)  # 为只读来源留下原始快照。
    gap = "models/rf/stage2.joblib"  # 选择已分卷合并的第二阶段文件作为可选缺件。
    if not complete:  # 只在目标不完整的场景制造缺口。
        (c.ROOT / gap).unlink()  # 删除目标副本而保留来源。
    inspected = set()  # 用集合合并同一来源文件的重复访问。
    original = mi.observed  # 保留原本的观测逻辑，不模拟文件摘要。

    # 用途　观察离线树内的检查覆盖
    # 参数　path 为待测文件路径
    # 返回与影响　返回原 observed 的测量结果，并向集合添加来源相对名
    # 上下游　安装器检查 → trace → 原测量函数
    # 例子与预期　来源端词表会记为 models/ntv3/vocab.json，目标端同名文件不计。
    def trace(path):  # 记录来源访问，再返回真实测量结果。
        if tiny.source in path.parents:  # 只统计来源树内的文件。
            inspected.add(str(path.relative_to(tiny.source)))  # 转换成清单中的相对路径格式。
        return original(path)  # 保持原文件读取和摘要行为。

    monkeypatch.setattr(mi, "observed", trace)  # 将跟踪器放到原文件观测位置。
    rec = result("--offline", tiny.source)  # 实际执行带目录的离线导入。
    assert inspected == {r["path"] for r in tiny.assets["files"] if r["path"] != "config/thresholds.tsv"}  # 全部 13 个外部文件均应核验，随工程提供的阈值不在离线树内。
    assert rec["copied_bytes"] == (0 if complete else (tiny.source / gap).stat().st_size)  # 仅复制缺件，完整目标不产生复制字节。
    assert rec["network_bytes"] == 0  # 离线模式绝不联网。
    assert old == snapshot(tiny.source)  # 来源的时间和内容都不变。
    assert_active()  # 完成后两种目标均能通过业务校验。


# 用途　构造清场受阻的成功现场
# 参数　tiny 为模拟安装树，monkeypatch 暂时阻止删除
# 返回与影响　返回成功回执，标记留在各目标目录
# 上下游　清场故障夹具 → 只读检查或损坏测试
# 例子与预期　leave_markers 后NTv3 模型目录、配套源码目录和 RF 目录各保留一个标记。
def leave_markers(tiny, monkeypatch):  # 保留已提交的有效回执和未删除的标记。
    original = Path.unlink  # 备份删除操作，其余文件仍照常处理。

    # 用途　注入仅限标记的删除故障
    # 参数　path 为拟删除路径，args 和 kwargs 传递原参数
    # 返回与影响　标记删除时报错，其他路径返回原调用结果
    # 上下游　安装提交完成 → stop → 标记留存
    # 例子与预期　遇到 PENDING 抛出 OSError。
    def stop(path, *args, **kwargs):  # 截获安装标记清理。
        if path.name == c.PENDING:  # 依据标记文件的名称判断。
            raise OSError("cleanup pending")  # 模拟成功提交后无法完成清理。
        return original(path, *args, **kwargs)  # 不影响临时材料等其他对象的正常移除。

    with monkeypatch.context() as patch:  # 只让初次安装处于清理受阻状态。
        patch.setattr(Path, "unlink", stop)  # 让路径对象的删除操作经过上述判断。
        return result("--offline", tiny.source)  # 返回有效回执以便测试逐个修改证据。


# 用途　修订四，验证残留标记下的检查无副作用
# 参数　tiny 为模拟材料，monkeypatch 构造未清场状态
# 返回与影响　无返回值，检查和业务均通过且现场不变
# 上下游　成功登记 → 残留三个标记 → 只读检查
# 例子与预期　检查退出 0，回执仍只有原先一份。
def test_fix4_cleanup_is_read_only(tiny, monkeypatch):  # 区分未完成清理与未完成登记。
    rec = leave_markers(tiny, monkeypatch)  # 获得实际提交成功但未完成清场的记录。
    assert len(list(c.ROOT.rglob(c.PENDING))) == 3  # 核实三类目录的标记都真实存在。
    old = snapshot(c.ROOT)  # 记录包括标记和回执在内的完整现场。
    assert_active()  # 业务端先验证该尝试已完成。
    assert mi.main(["--check"]) == 0  # 纯检查与业务准入应能识别同一有效提交。
    assert snapshot(c.ROOT) == old  # 只读调用没有自行清除标记。
    assert records() == [rec]  # 也没有为检查另建安装尝试。


# 用途　修订四，阻止错误标记或错误回执放行
# 参数　tiny 为合成资产，monkeypatch 制造残留，corrupt 选故障
# 返回与影响　无返回值，要求检查和业务均拒绝且不改现场
# 上下游　保留标记 → 破坏某项依据 → 对照两端行为
# 例子与预期　若标记对应的回执缺失，检查返回 1。
@pytest.mark.parametrize("corrupt", ["identifier", "wrong_key", "missing_key", "no_receipt",  # 对标记中的编号、请求摘要和回执存在性造错。
                                     "failed", "wrong_layout", "missing_time", "wrong_type"])  # 另测状态、布局、时间信息以及标记类型。
def test_fix4_failed_marker(tiny, monkeypatch, corrupt):  # 已残留的标记必须有完整且相符的成功记录。
    rec = leave_markers(tiny, monkeypatch)  # 先构造有效的残留标记组合。
    marker = c.ROOT / "models/rf" / c.PENDING  # 选定预测资产目录中的标记。
    body = c.read_json(marker)  # 读取其中登记的编号与请求摘要。
    receipt = c.ROOT / ".install/receipts" / (rec["install_id"] + ".json")  # 取得该次提交对应的回执位置。
    if corrupt == "no_receipt":  # 模拟回执文件已丢失。
        receipt.unlink()  # 删除唯一对应的模拟记录。
    elif corrupt in ("failed", "wrong_layout", "missing_time"):  # 这三种情况只改回执，不触碰标记。
        if corrupt == "failed":  # 模拟提交失败的状态。
            rec["status"] = "failed"  # 原来的成功声明不再成立。
        elif corrupt == "wrong_layout":  # 模拟目录布局和记录不一致。
            rec["layout_id"] = "0" * 64  # 用错误的布局摘要替换原值。
        else:  # 还需覆盖成功记录的必填字段。
            rec.pop("started_at")  # 删除开始时间使登记不完整。
        put(receipt, rec)  # 写回被破坏的模拟回执。
    else:  # 剩余情况保持回执，改写其中一个标记。
        if corrupt == "identifier":  # 模拟标记无法唯一定位正确安装。
            body["install_id"] = "not-an-id"  # 使用不合法的编号。
        elif corrupt == "wrong_key":  # 模拟标记中的请求摘要不符。
            body["key"] = "0" * 64  # 替换为错误的摘要值。
        elif corrupt == "missing_key":  # 覆盖缺少关键字段的情况。
            body.pop("key")  # 删除用于关联请求的摘要。
        else:  # 测试顶层结构类型不对。
            body = []  # 数组不能作为安装标记对象。
        put(marker, body)  # 仅修改选中的那个目录标记。
    old = snapshot(c.ROOT)  # 保存已布置好的异常状态。
    assert mi.main(["--check"]) == 1  # 诊断必须向调用者报告失败。
    with pytest.raises(c.Error):  # 业务端也不可进入实际载入。
        c.verified_assets({}, "predict")  # 检查预测用的模型目录组合。
    assert snapshot(c.ROOT) == old  # 失败诊断不可自动修复或清理现场。


# 用途　修订四，检验旧有效登记在重试后仍生效
# 参数　tiny 为合成目标，monkeypatch 控制清场和再次登记
# 返回与影响　无返回值，重试报错但旧登记仍有效
# 上下游　首轮清场未完 → 第二次落账失败 → 原集合复核
# 例子与预期　第二次返回 1 后，纯检查仍返回 0。
def test_fix4_second_registration_failure(tiny, monkeypatch):  # 后续尝试失败时不应损坏此前有效的标记。
    leave_markers(tiny, monkeypatch)  # 让首次登记已提交但标记未清。
    with monkeypatch.context() as patch:  # 只干预第二轮的最后写入。
        patch.setattr(mi, "save_receipt", fail_receipt)  # 模拟第二次无法发布回执。
        assert mi.main(["--offline", str(tiny.source)]) == 1  # 要求明确告诉调用者新尝试失败。
    assert_active()  # 先前已启用的集合仍可供业务检查。
    assert mi.main(["--check"]) == 0  # 纯检查应与业务端判断一致。


# 用途　修订二，核对登记与请求及定义的绑定
# 参数　tiny 提供部署材料，key 和 new_value 指定变更
# 返回与影响　无返回值，关联被破坏时加载前拒绝
# 上下游　显式配置导入 → 修改已绑定字段 → 编码前复核
# 例子与预期　把 source_dir 换为另一规范绝对路径仍会被拒绝。
@pytest.mark.parametrize("key,new_value", [  # 逐个替换已绑定的请求或结构字段。
    ("config_sha256", "9" * 64), ("config_file", "/another/valid.json"),  # 摘要外观合法、路径也是绝对路径，仍须检出与原请求不符。
    ("source_dir", "/elsewhere"), ("request_sha256", None),  # 测试来源路径变更以及请求凭据缺失。
    ("licence", {"sources": []}), ("compatibility", []),  # 另测空来源列表与错误的兼容性容器。
])  # 六类变更均不应通过业务检查。
def test_fix2_rebound_request(tiny, key, new_value):  # 避免把一份回执错误绑定到不同请求。
    put(Path("chosen.json"), {"threads": 2})  # 建立可按摘要识别的配置样本。
    rec = result("--config", "chosen.json", "--offline", tiny.source)  # 显式提供配置和材料路径使两者都进入请求。
    assert_active()  # 先确认完整的正确登记可用。
    rec[key] = new_value  # 仅改变选定字段，保持其他证据原样。
    put(c.ROOT / ".install/receipts" / (rec["install_id"] + ".json"), rec)  # 在原安装编号下保存异常样本。
    with pytest.raises(c.Error):  # 损坏证据不能支撑新的准入判断。
        c.verified_assets({}, "encode")  # 通过真实的加载前置校验验证拒绝。


# 用途　修订四，防止用其他成功记录抵消当前标记
# 参数　tiny 提供合成树，monkeypatch 中断新登记的清场
# 返回与影响　无返回值，旧记录仍可查到，但业务和检查均拒绝
# 上下游　旧登记 → 新登记留标记 → 丢失新回执 → 拒绝
# 例子与预期　仅剩旧回执时 registered 能找到成功，--check 仍退出 1。
def test_fix4_different_receipt_cannot_clear_marker(tiny, monkeypatch):  # 同一目录的旧成功不能充当本次未确认的提交。
    populate(tiny.source)  # 为第一次登记准备完整目标。
    old = result("--offline")  # 获取一个独立的旧成功编号。
    assert_active()  # 确认初始记录与材料完全合格。
    (c.ROOT / "models/rf/stage2.joblib").unlink()  # 删除一个目标，使后续导入确实需要补件。
    new = leave_markers(tiny, monkeypatch)  # 补齐文件并留下指向新安装编号的标记。
    assert old["install_id"] != new["install_id"]  # 核对两轮安装身份互不混淆。
    receipt = c.ROOT / ".install/receipts" / (new["install_id"] + ".json")  # 准确定位第二次提交记录。
    receipt.unlink()  # 只移除新记录，不触动旧成功回执。
    # 同一组目录已有一次成功登记，需验证后续异常是否会干扰它。
    assert c.registered(c.model_dirs({}))  # 证明宽泛查询能找到旧成功，故不能仅依赖该判断。
    before = snapshot(c.ROOT)  # 保存待检查的实际状态。
    assert mi.main(["--check"]) == 1  # 检查应寻找标记指定的回执并因缺失而拒绝。
    with pytest.raises(c.Error):  # 业务端同样必须精确核对当前标记。
        c.verified_assets({}, "encode")  # 编码开始前就应检出未获确认的提交。
    assert snapshot(c.ROOT) == before  # 前后快照相同，保留现场供进一步复核。

