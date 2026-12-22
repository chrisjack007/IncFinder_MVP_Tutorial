"""PUB v2: exercise only inert bytes, miniature RF fixtures and local checks."""  # 合成字节仅用于测试安装过程，全程不反序列化模型。
import json  # 序列化嵌套回执，便于搜索意外保留的敏感值。
import os  # 模拟有效用户编号改变，检查登记能否跨用户沿用。
import shutil  # 复制带回执的整套测试工程来模拟搬迁。
from pathlib import Path  # 以路径对象定位回执、机器标识和临时配置。

import pytest  # 借助夹具隔离目录和补丁，逐个验证预期异常。

from test_installer import (  # 沿用本工程已有的安装测试环境，避免另造一套校验规则。
    assert_active, c, local, mi, populate, put, result, snapshot, tiny, transfer,  # tiny 提供合成文件，local 接管下载，mi 和 c 分别负责安装与业务校验。
)  # 这些导入让本模块能直接请求同名夹具并复用快照和回执辅助函数。


# 用途　定位安装回执文件
# 参数　row 为含 install_id 的回执对象
# 返回与影响　返回本工程回执路径，不检查文件是否存在
# 上下游　安装结果 → receipt_path → 故障注入
# 例子与预期　编号为 demo 时得到 .install/receipts/demo.json 所在路径。
def receipt_path(row):  # 用一次安装尝试的编号定位要修改或检查的那份记录。
    return c.ROOT / ".install/receipts" / (row["install_id"] + ".json")  # 即使多次尝试共用目标，回执也按各自的安装编号分开存放。


# 用途　核对纯检查的状态和只读约束
# 参数　capsys 捕获输出，code 为期望退出码，expected 为应出现的文本，args 为可选参数序列
# 返回与影响　无返回值，打印状态摘要并验证子项未改变
# 上下游　登记或故障用例 → mi.main → 快照比对
# 例子与预期　完整未登记时 check(capsys, 1, "registration=unregistered") 应通过。
def check(capsys, code, *expected, args=()):  # 将退出码、终端输出和目录变化作为三组独立证据。
    before = snapshot(c.ROOT)  # 记录本次检查前所有子项的修改时间及普通文件摘要。
    capsys.readouterr()  # 清走同一用例上一次操作的输出，防止旧消息误满足断言。
    assert mi.main([*args, "--check"]) == code  # 在指定配置参数之后附加纯检查标志，经实际入口取得返回码。
    captured = capsys.readouterr()  # 同时取得标准输出中的状态和标准错误中的诊断。
    print("check", code, captured.out.splitlines()[-1], captured.err.strip())  # 日志保留末行汇总，便于对读同一目录在不同时点的状态。
    assert all(value in captured.out for value in expected), captured.out  # 每个预期片段都要出现，失败时提供完整输出用于定位缺项。
    assert snapshot(c.ROOT) == before  # 若新增回执、改写标记或只改变已有文件时间，前后快照都会不同。


# 用途　验证 PUB-F01 的完整未登记情形
# 参数　tiny 提供小样，capsys 读取检查结果
# 返回与影响　无返回值，在临时工程中就地登记一次
# 上下游　目标已齐 → 只读检查 → 登记 → 业务预检
# 例子与预期　首次检查退出 1，原地登记后检查退出 0。
def test_f01_complete_requires_local_registration(tiny, capsys):  # 用同一套材料检验 PUB-F01 的登记前后状态。
    populate(tiny.source)  # 将模拟 NTv3 的 7 个文件、4 个源码文件和 2 个 RF 权重放入默认位置，暂时不写安装回执。
    check(capsys, 1, "integrity=complete", "compatibility=compatible",  # 此时完整性和环境兼容性均通过，纯检查仍应返回 1。
          "registration=unregistered", "readiness=not_ready")  # 诊断应明确缺少本工程登记，避免用户误以为要重新下载。
    with pytest.raises(c.Error):  # 只读检查不能给业务端授予启用状态。
        c.verified_assets({}, "encode")  # 以默认布局请求编码所需的文件，应在加载前拒绝。
    result("--offline")  # 在目标位置重新核验并登记已有小样，不从外部复制。
    check(capsys, 0, "integrity=complete", "compatibility=compatible",  # 登记后再次检查这组文件，前两个维度不变，退出码变为 0。
          "registration=registered", "readiness=ready")  # 有效登记和技术就绪现在应当同时成立。
    assert_active()  # 编码与预测的加载前校验应各返回相应的路径集合。


# 用途　核对资产定位和回执顺序
# 参数　tiny 提供可重排的资产条目及来源
# 返回与影响　无返回值，重排隔离定义并执行离线导入
# 上下游　两表重排 → 计划解析 → 回执核对
# 例子与预期　两表逆序后第 0 项仍是阈值，第 8 项仍属 vendor。
def test_mapping_by_path_not_input_order(tiny):  # 验证回执位置仅由约定的输出顺序决定。
    expected = [item["path"] for item in c.delivery()[0]["files"]]  # 先存下安装计划中十三个规范相对路径，作为重排前的参考。
    tiny.assets["files"].reverse()  # 逆序摆放资产条目，使按数组位置拼接的错误显现。
    tiny.plan["sources"] = dict(reversed(tiny.plan["sources"].items()))  # 另将来源对象的键反向插入，测试解析是否依赖 JSON 排版。
    tiny.pin()  # 仅在隔离夹具里重新计算变更后的清单摘要，排除原字节校验的干扰。
    rec = result("--offline", tiny.source)  # 从完整来源导入，按实际生成的回执检查顺序。
    assert [item["path"] for item in rec["items"]] == ["config/thresholds.tsv", *expected]  # 第一项是工程阈值，外部条目必须与重排前逐路径相同。
    assert [item["source_id"] for item in rec["items"]] == (  # 还需检查每个位置指向哪个来源，防止文件与来源配错。
        ["project"] + ["ntv3"] * 7 + ["vendor"] * 4 + ["rf"] * 2)  # 固定分组为工程一项、模型七项、配套源码四项、随机森林两项。
    assert_active()  # 再验证业务端也能接受按路径生成的这份回执。


# 用途　验证错误定义不能用于取件
# 参数　tiny 为微型工程，case 指定一种清单缺陷
# 返回与影响　无返回值，仅改变夹具的测试定义并检查失败阶段
# 上下游　参数化缺陷 → 清单读取 → 安装准备
# 例子与预期　case 为 float 时即使 2.0 与 2 数值相等也须拒绝。
@pytest.mark.parametrize("case", ["duplicate_path", "duplicate_key", "extra", "float", "missing",  # 分别构造重复路径、重复键、多余字段、错误数值类型及必需字段缺失。
                                  "old", "unsigned", "tag", "vendor_mode", "repository", "escape"])  # 另验旧格式、字节漂移、非固定版本、取件方式、仓库和路径异常。
def test_invalid_definitions(tiny, case):  # 每轮只引入一种异常，要求安装器在准备阶段立即停止。
    data = tiny.plan  # 取得夹具的分发对象，以下字段改动会由 pin 写入测试文件。
    if case == "duplicate_path":  # 模拟资产表对同一路径作多次声明。
        tiny.assets["files"].append(tiny.assets["files"][0])  # 追加首条记录，避免先转字典使重复项被悄悄覆盖。
    if case == "extra":  # 模拟把已移除的逐件定义重新塞回分发清单。
        data["files"] = []  # 即使是空数组，顶层也只允许已约定的四个键。
    if case == "float":  # 验证清单版本的 JSON 数值类型。
        data["schema"] = 2.0  # 浮点 2.0 和整数 2 比较相等，只有严格检查类型才能分辨。
    if case == "missing":  # 检查获取条件和来源之外的许可定位是否完整。
        data["sources"]["ntv3"].pop("license_ref")  # 删掉权重来源的许可引用，应无法构成完整来源。
    if case == "old":  # 模拟沿用上版分发格式。
        data["schema"] = 1  # 用旧编号标记新内容，防止安装器自行猜测兼容格式。
    if case == "tag":  # 验证 RF 只能来自指定的发行标签。
        data["sources"]["rf"]["tag"] = "latest"  # 用随时间变化的标识替代固定版本，应拒绝获取。
    if case == "vendor_mode":  # 尝试给用户自备源码开放在线下载。
        data["sources"]["vendor"]["acquisition"] = "official_download"  # 只改获取方式也会破坏核准的来源约束。
    if case == "repository":  # 检查模型仓库与修订号是否一起核实。
        data["sources"]["ntv3"]["repository"] = "unknown/example"  # 即使修订号没变，也不能把请求指向陌生仓库。
    if case == "escape":  # 验证相对路径本身必须是清单认可的规范形式。
        tiny.assets["files"][0]["path"] = "models/rf/../rf/stage1.joblib"  # 含父路径成分的别名即使落到同一文件也应拒绝。
    tiny.pin()  # 更新隔离清单和校验常量，让结构错误实际走到内容核验。
    f = c.CFG / "model_delivery.json"  # 下两种情形需直接操作原始 JSON 字节。
    if case == "unsigned":  # 检查清单摘要是否覆盖全部字节。
        f.write_bytes(f.read_bytes() + b"\n")  # 在核定后再追加换行，语义没变但原文件摘要已失效。
    if case == "duplicate_key":  # 用文本构造无法在普通字典里共存的同名键。
        f.write_text('{"schema":2,' + f.read_text()[1:])  # 在首个左花括号后再写一次 schema，两个取值相同也算重复。
        original_digest = c.DELIVERY  # 保存夹具当前的可信摘要，稍后检查临时替换是否还原。
        # 即使摘要已核准，重复的 JSON 键也会使字段含义不唯一。
        with pytest.MonkeyPatch.context() as patch:  # 缩小摘要补丁的作用域，避免污染随后对原状态的检查。
            patch.setattr(c, "DELIVERY", c.sha(f))  # 让测试用摘要匹配新字节，从而单独验证重复键拒绝逻辑。
            assert result(code=1)["phase"] == "setup"  # 若解析器只保留最后一个值，这次就不会在准备阶段失败。
        assert c.DELIVERY == original_digest  # 离开补丁作用域时应恢复原来的校验常量。
    else:  # 其余异常不需要给重复键单独设置可信摘要。
        assert result(code=1)["phase"] == "setup"  # 每种定义错误均须返回 1 并止于 setup，不得进入传输。


# 用途　阻止对缺损的配套源码自动发起请求
# 参数　tiny 为隔离材料，kind 表示缺陷，mode 选择入口
# 返回与影响　无返回值，改变一份合成源码，检查诊断与来源保护
# 上下游　四个入口 × 三种缺陷 → 预检 → 失败回执
# 例子与预期　同址模式缺少分词器时，返回 1 并报告文件名及修订 C。
@pytest.mark.parametrize("kind", ["missing", "changed", "link"])  # 把用户自备代码的三种缺陷分别带入每个安装入口。
@pytest.mark.parametrize("mode", ["default", "bare", "same", "source"])  # 默认、裸离线、同址和异址共四条路径，形成十二种组合。
def test_code_never_fetched(tiny, kind, mode):  # 验证任何一种组合都不能自动获取或修补上游源码。
    if mode != "source":  # 前三种入口直接检查本工程树中的已放置材料。
        populate(tiny.source)  # 先按正确布局放齐小样，随后只改变其中一件。
    base = tiny.source if mode == "source" else c.ROOT  # 异址导入考察来源损坏，其余情形考察目标损坏。
    f = base / "vendor/ntv3/tokenization_ntv3.py"  # 选择四件源码中的分词器文件作为故障位置。
    original = f.read_bytes()  # 保存原长度，便于生成等长却不同内容的替代物。
    f.unlink()  # 先删除测试文件，缺件情形至此完成。
    if kind == "changed":  # 让替代文件通过单纯的大小比较。
        f.write_bytes(b"!" * len(original))  # 用等长感叹号改写内容，要求摘要检查识别差异。
    if kind == "link":  # 检验以另一个文件的链接假冒源码的情形。
        f.symlink_to(base / "vendor/ntv3/__init__.py")  # 指向同目录中的另一件样本，目标存在也不能跟随。
    args = {"default": [], "bare": ["--offline"], "same": ["--offline", c.ROOT],  # 区分不带参数、只核原地和显式指定相同来源。
            "source": ["--offline", tiny.source]}[mode]  # 另备独立目录入口，由本轮模式选择完整实参。
    old = snapshot(tiny.source)  # 取样时人工故障已存在，后续只衡量安装器造成的变化。
    rec = result(*args, code=1)  # 用实参调用安装器，取出本次退出 1 的失败回执。
    assert rec["network_bytes"] == rec["copied_bytes"] == 0  # 在任何数据传输之前发现异常，两种字节计数均须为零。
    assert set(rec["access"].values()) == {"not_attempted"}  # 请求被拒时也可能没有收到字节，所以还要核实从未尝试访问。
    assert snapshot(tiny.source) == old  # 即使是损坏的来源，也必须保留原样供用户处理。
    assert c.VENDOR_REVISION in rec["error"]["reason"] and f.name in rec["error"]["reason"]  # 诊断同时指出需要补正的文件名和上游固定修订 C。


# 用途　验证自备权重缺件优先于 RF 下载
# 参数　tiny 提供本地两组材料和 RF 样本
# 返回与影响　无返回值，制造两个目标缺口并检查访问记录
# 上下游　不完整 A 组 → 默认安装 → 获取前停止
# 例子与预期　同时缺 config.json 和 stage1.joblib 时，没有来源被访问。
def test_ntv3_missing_no_network(tiny):  # 同时安排模型与 RF 缺口，检验默认入口的预检次序。
    populate(tiny.source)  # 先建立原本完整可通过检查的目标。
    (c.ROOT / "models/ntv3/config.json").unlink()  # 删除 A 组模型配置，使用户自备的七件不再完整。
    (c.ROOT / "models/rf/stage1.joblib").unlink()  # 同时删除允许补取的第一阶段权重，观察有无过早联网。
    rec = result(code=1)  # 默认安装应在发现 A 组不全时失败。
    assert "config.json" in rec["error"]["reason"]  # 用户应能从诊断中找出需补齐的具体原件。
    assert set(rec["access"].values()) == {"not_attempted"}  # 即便 RF 也缺失，安装器仍须在发起请求前停止。


# 用途　验证受限来源不能生成自动请求地址
# 参数　tiny 提供来源定义，group 取 vendor 或 ntv3
# 返回与影响　无返回值，检查地址构造时的异常
# 上下游　来源对象 → url_for → 预期拒绝
# 例子与预期　vendor 配置传入时抛出 c.Error。
@pytest.mark.parametrize("group", ["vendor", "ntv3"])  # 将当前不开放自动下载的两组来源分别送入地址生成函数。
def test_no_http_source_for_disabled_groups(tiny, group):  # 从安装器内部再次验证来源约束，防止遗漏上层预检。
    with pytest.raises(c.Error):  # 预期在形成下载地址前报告配置错误。
        mi.url_for(tiny.plan["sources"][group], "config.json")  # 给定实际来源对象和文件名，仅构造地址，不发送请求。


# 用途　校验成功回执中各项技术证据
# 参数　tiny 提供完整材料，capsys 核对输出，field 选择篡改字段
# 返回与影响　无返回值，改写临时回执并检查拒绝结果
# 上下游　有效登记 → 单项篡改 → 只读和业务重查
# 例子与预期　将离线导入回执中的网络字节改成 5 后，应报告未登记。
@pytest.mark.parametrize("field", ["schema", "layout", "licence", "access", "action", "bytes"])  # 依次更改格式、布局、来源、访问、动作及传输量。
def test_cannot_inherit_or_forge_receipt(tiny, capsys, field):  # 让文件始终完好，只破坏成功回执的一方面证据。
    row = result("--offline", tiny.source)  # 先合法完成一次小样离线导入，取得基准记录。
    if field == "schema":  # 验证登记格式有独立的版本约束。
        row["schema"] = 1  # 保留其余技术内容，单独换成旧回执编号。
    if field == "layout":  # 模拟当前工程读取其他布局的成功记录。
        row["layout_id"] = "0" * 64  # 用长度正确但与本机布局无关的摘要替换原值。
    if field == "licence":  # 检验回执内来源记录是否与分发清单一致。
        row["licence"]["sources"]["vendor"]["acquisition"] = "official_download"  # 将自备源码伪装成可以自动下载的来源。
    if field == "access":  # 检查离线请求与实际联网结果是否自洽。
        row["access"]["vendor"] = "success"  # 虚报已成功访问自备源码仓库，与离线方式冲突。
    if field == "action":  # 检查逐件实际动作是否受获取途径约束。
        row["items"][8]["action"] = "downloaded"  # 第 0 项是阈值，1 到 7 为 A 组，第 8 项是第一份 C 组代码。
    if field == "bytes":  # 核实未联网时的字节计数约束。
        row["network_bytes"] = 5  # 伪造五个网络字节，模拟离线声明与传输量矛盾。
    put(receipt_path(row), row)  # 在临时工程按原编号改写回执，保留全部模型小样。
    check(capsys, 1, "integrity=complete", "registration=unregistered")  # 文件仍完整，但失效的登记不能用于判定就绪。
    with pytest.raises(c.Error):  # 业务加载前也必须拒绝这份不可信记录。
        c.verified_assets({}, "predict")  # 通过预测阶段校验入口检查，避免仅终端状态发生变化。


# 用途　验证同一套外部文件需要按本地上下文独立登记
# 参数　tiny 为小样，monkeypatch 模拟变化，capsys 捕获输出，boundary 选择变更维度
# 返回与影响　无返回值，新建登记并核对外部文件未变
# 上下游　首次登记 → 模拟环境改变 → 重新登记
# 例子与预期　复制工程和旧回执后先报告未就绪，重新登记生成新编号。
@pytest.mark.parametrize("boundary", ["host", "user", "project"])  # 单独考察机器、有效系统用户和工程目录三个变化维度。
def test_private_layout_boundary(tiny, monkeypatch, capsys, boundary):  # 复用同一份外部材料，隔离登记所依赖的本地上下文。
    cfg = {k: str(tiny.source / v) for k, v in c.MODEL_DIRS.items()}  # 生成三键齐全的配置，全部指向同一套外部小样。
    put(c.CFG / "local.json", cfg)  # 将配置保存在临时工程中，后续省略命令行配置参数。
    old_files = snapshot(tiny.source)  # 保存外部文件指纹，检测两次登记是否写入共享位置。
    first = result("--offline")  # 第一次仅就地登记，不移动外部材料。
    if boundary == "host":  # 模拟相同工程移动到其他机器。
        original = Path.read_text  # 保存原读取方法，使清单和其他文件仍按原方式读取。
        machine = Path("/etc/machine-id")  # 只对本机布局摘要所需的机器标识路径做替换。
        other = "a" * 32 if original(machine).strip() != "a" * 32 else "b" * 32  # 生成格式正确且确定不同的模拟标识，无需写入系统文件。
        monkeypatch.setattr(Path, "read_text", lambda p, *a, **k:  # 暂时拦截路径的文本读取，以便分辨读取目标。
                            other if p == machine else original(p, *a, **k))  # 仅返回替代机器标识，其余路径完整转交原读取函数。
    elif boundary == "user":  # 模拟同机上其他系统用户读取相同路径。
        old_uid = os.geteuid()  # 获取当前进程的有效用户编号，只用于构造不同的测试值。
        monkeypatch.setattr(os, "geteuid", lambda: old_uid + 1)  # 让查询函数返回另一编号，不改变进程的实际权限。
    else:  # 第三种情形只迁移临时工程。
        new = c.ROOT.parent / "second independent project"  # 选择与原工程同层的独立新目录。
        shutil.copytree(c.ROOT, new)  # 连同配置和成功回执一起复制，检验照搬登记是否会生效。
        monkeypatch.setattr(c, "ROOT", new)  # 将工程定位切换到副本，改变登记对应的工程实例。
        monkeypatch.setattr(c, "CFG", new / "config")  # 配置也从新工程读取，外部模型路径仍指向原件。
    check(capsys, 1, "registration=unregistered", "readiness=not_ready")  # 三种变化都应使当前环境报告未登记且未就绪。
    with pytest.raises(c.Error):  # 在新登记完成前，业务端不得使用带来的成功记录。
        c.verified_assets(cfg, "encode")  # 仍用相同外部路径请求编码校验，单独观察登记边界。
    second = result("--offline")  # 在新的本地上下文重新核实并登记同一套文件。
    assert first["install_id"] != second["install_id"]  # 两次登记各用自己的安装编号。
    assert first["layout_id"] != second["layout_id"]  # 即使材料相同，改变本地上下文也应改变布局摘要。
    assert "resumed_from" not in second  # 新登记与原尝试无恢复关系，不得继承续装编号。
    assert snapshot(tiny.source) == old_files  # 安装回执存放在各自工程中，外部材料不应变化。
    assert_active(cfg)  # 重新登记后，编码及预测前置校验均应恢复正常。


# 用途　分开检验文件完整性和运行环境兼容性
# 参数　tiny 提供完好小样，monkeypatch 替换版本查询，capsys 捕获诊断
# 返回与影响　无返回值，临时改变依赖版本读数
# 上下游　已登记工程 → 模拟版本偏差 → 加载前拦截
# 例子与预期　joblib 返回 0.0 时文件仍完整，兼容性失败。
def test_check_compatibility_and_integrity_are_distinct(tiny, monkeypatch, capsys):  # 固定文件内容，只改变运行依赖的版本信息。
    result("--offline", tiny.source)  # 先以兼容环境建立完整的临时登记。
    version = c.metadata.version  # 记录原版本查询函数，其他依赖继续返回真实值。
    monkeypatch.setattr(c.metadata, "version", lambda k: "0.0" if k == "joblib" else version(k))  # 只将 joblib 版本模拟为不兼容的 0.0，不改动实际软件包。
    check(capsys, 1, "integrity=complete", "compatibility=incompatible", "readiness=not_ready")  # 诊断需保留文件完整这一事实，同时报告不兼容与未就绪。
    with pytest.raises(c.Error):  # 环境不兼容时应在读取权重前停止。
        c.verified_assets({}, "predict")  # 即使 RF 小样字节无误，预测前校验也应失败。


# 用途　确认登记后按需复查文件
# 参数　tiny 为临时工程，capsys 捕获状态，target 为目标相对路径，stage 为业务阶段
# 返回与影响　无返回值，改动已登记文件并验证拒绝
# 上下游　合法登记 → 等长改写 → 业务端重新校验
# 例子与预期　替换阈值后，编码和预测入口都要拒绝。
@pytest.mark.parametrize("target,stage", [  # 将被改写的路径与需要重查该文件的阶段配对。
    ("config/thresholds.tsv", "encode"), ("config/thresholds.tsv", "predict"),  # 阈值在编码和预测前均需复核，不能仅验证一次。
    ("vendor/ntv3/__init__.py", "encode"), ("models/ntv3/model.safetensors", "encode"),  # 自备模块和模型权重必须在编码加载前再次核实。
    ("models/rf/stage2.joblib", "predict"), ("config/model_delivery.json", "predict"),  # 第二阶段权重或分发清单变化都应阻止预测。
])  # 六种组合分别检查只读入口和业务加载前校验。
def test_recheck_after_registration(tiny, capsys, target, stage):  # 观察已登记材料遭到等长替换后的行为。
    result("--offline", tiny.source)  # 先取得可信成功记录，确保后续失败由文件变化引起。
    f = c.ROOT / target  # 只选择本轮临时工程内的一件材料。
    f.write_bytes(b"!" * f.stat().st_size)  # 长度保持不变，摘要变化必须足以阻断启用。
    check(capsys, 1, "readiness=not_ready")  # 不论是清单还是实物异常，纯检查都不得再报就绪。
    with pytest.raises(c.Error):  # 要求业务端也能发现登记之后的替换。
        c.verified_assets({}, stage)  # 分别检查目标阶段所需文件，不实际加载小样。


# 用途　验证命令行错误不会暴露私密输入
# 参数　tiny 隔离工程，capsys 收集输出，args 是错误参数列表
# 返回与影响　无返回值，核实退出码和目录状态
# 上下游　无效命令 → 解析器 → 脱敏诊断
# 例子与预期　传入未支持的令牌选项时退出 2，错误提示不含测试值。
@pytest.mark.parametrize("args", [["--token", "private-example"], ["--check=private-example"],  # 用虚构的敏感值测试未知参数和布尔选项误带值。
                                  ["--offline", "https://example.invalid/?private-example"],  # 离线来源必须是本地目录，避免把查询串当路径留存。
                                  ["--config", "https://example.invalid/?private-example"]])  # 配置文件参数同样禁止传入带私密值的网址。
def test_invalid_args_do_not_echo_secrets(tiny, capsys, args):  # 确认用法错误不会回显用户误输入的值。
    before = snapshot(c.ROOT)  # 在参数解析前记录完整临时工程状态。
    with pytest.raises(SystemExit) as exc:  # 命令行用法错误通过 SystemExit 交回退出状态。
        mi.main(args)  # 将原始参数送至实际解析入口，未进入安装流程。
    assert exc.value.code == 2  # 用法错误应与检查未就绪的退出码 1 区分。
    assert "private-example" not in capsys.readouterr().err  # 诊断可提示参数不合法，但不能打印测试敏感值。
    assert snapshot(c.ROOT) == before  # 拒绝参数时不得新建回执或模型目录。


# 用途　分辨请求失败与没有尝试访问
# 参数　tiny 为合成材料，local 提供 RF 回环环境，monkeypatch 模拟连接失败
# 返回与影响　无返回值，检查访问状态和脱敏回执
# 上下游　默认获取 → 拒绝连接 → 记录结果
# 例子与预期　尚未收到正文就失败时，RF 为 failed 且网络字节为 0。
def test_http_failure_before_first_byte(tiny, local, monkeypatch):  # 模拟发起 RF 请求后还没收到正文就出现错误。
    # 用途　模拟连接阶段的底层异常
    # 参数　url 为请求地址，headers 为请求头，本例无需读取二者
    # 返回与影响　不返回响应，立即抛出带测试值的 OSError
    # 上下游　transfer._open → refused → 传输异常处理
    # 例子与预期　任意地址调用均失败，原始测试值不应进入回执。
    def refused(url, headers):  # 在传输的最外层连接处注入失败。
        raise OSError("private-example")  # 让异常携带虚构私密值，检验上层诊断是否脱敏。
    monkeypatch.setattr(transfer, "_open", refused)  # 用失败函数接管本轮请求，避免发出真实连接。
    rec = result(code=1)  # 从失败回执中查看尝试状态和接收字节数。
    assert rec["access"] == {"ntv3": "not_attempted", "vendor": "not_attempted", "rf": "failed"}  # 两组自备材料无需访问，只有 RF 应记为访问失败。
    assert rec["network_bytes"] == 0 and "private-example" not in json.dumps(rec)  # 零传输不表示未尝试，回执也不能保留原始错误中的敏感值。


# 用途　验证缓存恢复与实际网络访问分别记载
# 参数　tiny 为小样，local 保存请求，monkeypatch 模拟写回执失败
# 返回与影响　无返回值，按原命令重试并检查恢复关联
# 上下游　写入失败 → 复查缓存 → 成功登记
# 例子与预期　重跑保留 resumed_from，服务端没有收到新请求。
def test_cached_parts_do_not_count_as_online_access(tiny, local, monkeypatch):  # 首轮取得全部模拟材料后，故意使最后登记失败。
    with monkeypatch.context() as patch:  # 将故障限制在第一次尝试，重跑时恢复正常写入。
        patch.setattr(mi, "save_receipt", lambda row: (_ for _ in ()).throw(OSError()))  # 在保存回执时抛出写入错误，保留可继续使用的合格缓存。
        assert mi.main([]) == 1  # 不能完成登记时必须返回失败，即使已收到全部字节。
    local.requests.clear()  # 清空回环请求记录，只统计第二次调用的访问。
    success = result()  # 原命令再次执行，应复用首次核实过的材料。
    assert not local.requests and success["network_bytes"] == 0  # 同时检查服务端请求与回执计数，确保没有重复下载。
    assert set(success["access"].values()) == {"not_attempted"}  # 复用缓存不能被记作本轮成功访问官方来源。
    assert "resumed_from" in success  # 第二次回执应能追溯到导致中断的原尝试。


# 用途　阻止冲突日志冒充续传依据
# 参数　tiny 提供工程，local 控制分卷中断并保存请求
# 返回与影响　无返回值，改写一次旧记录的请求摘要
# 上下游　末卷中断 → 摘要冲突 → 拒绝重试
# 例子与预期　将请求摘要替换为全零，重跑不会再请求末卷。
def test_failed_journal_binding(tiny, local):  # 仅保留上一次的编号不足以证明允许继续该请求。
    local.fault = "stage2.joblib.part-022"  # 将模拟故障放在最后一卷，留下可供续传的前缀。
    row = result(code=1)  # 读出传输中断时保存的部分完成记录。
    row["request_sha256"] = "0" * 64  # 改写请求摘要，制造工作日志与回执冲突。
    put(receipt_path(row), row)  # 维持原回执文件名，使编号仍能被查到。
    local.requests.clear()  # 排除首次获取记录，只观察重新尝试时的请求。
    assert not result(code=1).get("resumed_from")  # 重试应失败，不能宣称已从不可信的旧记录恢复。
    assert not local.requests  # 必须先核实恢复关系，不能抢先请求剩余卷。


# 用途　检验分卷完整性和异常发生阶段
# 参数　tiny 提供分卷清单，local 提供回环服务，failure 指定故障
# 返回与影响　无返回值，检查未启用以及加载前拒绝
# 上下游　分卷定义或内容异常 → 安装失败 → 业务复查
# 例子与预期　删除第六卷摘要时在 setup 拒绝，末卷短读则在 acquire 停止。
@pytest.mark.parametrize("failure", ["reorder", "dropped", "wrong_size"])  # 分别检验摘要乱序、卷数不足和末卷短读。
def test_rf_part_integrity(tiny, local, failure):  # 区分定义本身无效与传输时内容异常。
    hashes = tiny.plan["sources"]["rf"]["multipart"]["sha256"]  # 取得第二阶段权重的有序摘要数组。
    if failure == "reorder":  # 将两份不同内容的分卷摘要错配。
        hashes[0], hashes[1] = hashes[1], hashes[0]  # 保留卷数和每个摘要长度，迫使逐卷校验发现问题。
    elif failure == "dropped":  # 模拟清单遗漏中间一卷。
        hashes.pop()  # 去掉第六个摘要后只剩二十一卷，应在准备阶段拒绝。
    else:  # 最后一种故障保留正确的清单定义。
        local.fault = "stage2.joblib.part-022"  # 让回环服务只交付末卷的一部分，实收长度不足。
    tiny.pin()  # 按夹具改动重算可信摘要，仅测试分卷结构和传输校验。
    failed = result(code=1)  # 预期三种异常均以非零状态结束。
    assert not failed["activated"]  # 合格的前几卷也不能让不完整的模型启用。
    with pytest.raises(c.Error):  # 通过实际加载前校验验证失败成果不可用。
        c.verified_assets({}, "predict")  # 清单无效和缺少登记均应阻断预测阶段。
    if failure == "dropped":  # 卷数不符时，无需等到读取任何真实内容。
        assert not local.requests and failed["phase"] == "setup"  # 在 setup 阶段返回，回环服务不应收到请求。
    else:  # 摘要错序和正文短读需要在实际传输中识别。
        assert failed["phase"] == "acquire" and not c.registered(c.model_dirs({}))  # 确认故障发生在获取阶段，且未留下可生效的成功登记。

# 用途　防止网址以目录形式写入布局
# 参数　tiny 提供临时配置，capsys 读取输出，key 选择一个目录键
# 返回与影响　无返回值，核对诊断、回执和目录没有泄漏或误建
# 上下游　本地配置 → 路径解析 → 提前拒绝
# 例子与预期　若 rf_dir 误填带查询串的网址，回执不应记录 location。
@pytest.mark.parametrize("key", ["nt_dir", "rf_dir", "vendor_dir"])  # nt_dir、vendor_dir、rf_dir 这三个键均可能误填带凭据的地址，逐一覆盖。
def test_config_rejects_signed_url_before_recording_layout(tiny, capsys, key):  # 要求在计算目标布局前就排除带敏感信息的网址。
    values = dict(c.MODEL_DIRS)  # 复制默认三键，避免改写公共模块中的目录定义。
    values[key] = "https://example.invalid/assets?private-example"  # 仅替换一个路径，用虚构查询值追踪可能的泄漏。
    put(c.CFG / "local.json", values)  # 写入本地测试配置，确保配置读取路径也会受检。
    rec = result("--offline", tiny.source, code=1)  # 即使来源完全可用，错误的目标配置仍应先被拒绝。
    captured = capsys.readouterr()  # 同时检查普通输出与错误提示。
    assert "private-example" not in captured.out + captured.err + json.dumps(rec)  # 在两个终端通道和序列化回执中搜索同一测试值。
    assert "location" not in rec and not rec["copied_bytes"]  # 尚未解析出可信布局，不能保存目标路径或开始复制。
    assert not (c.ROOT / "https:").exists()  # 防止把网址前缀误作相对目录并在工程内创建它。
