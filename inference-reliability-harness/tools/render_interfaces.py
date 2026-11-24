"""Render source interfaces and reviewed execution paths from the current checkout."""
import ast
from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from reliability_harness import engine_operations, net, observability, resource_control, sglang, vllm
from reliability_harness.operations import Registry, register_kernel


DESCRIPTIONS = {
    "__init__": "导出同步 Python 会话入口 Harness。",
    "__main__": "将 python -m reliability_harness 交给 CLI main。",
    "api": "会话、事件循环、操作库装配、目标互斥和最终结果。",
    "batch": "启动服务前编译整组用例，保存 PreparedCase。",
    "cli": "run、validate、operations、replay 命令与 JSON 归档。",
    "environment": "读取部署模板，启动、探活、替换、释放当前服务。",
    "_linux_scope": "在目标 PID 命名空间执行所属进程、连接与资源操作。",
    "formats": "YAML 标量、重复键与位置诊断，加载 case/result Schema。",
    "planning": "校验用例流程、参数和引用，固定本次使用的操作绑定。",
    "flow": "遍历流程，确定循环记录的列与调用位置。",
    "execution": "执行流程、重试和超时，管理句柄与可见事实。",
    "evaluation": "引用、布尔表达式和 jq 判定，按归档事实重放。",
    "operations": "操作契约与冻结注册表，以及通用内核运算。",
    "engine_operations": "声明跨引擎操作的参数、输出和完成条件。",
    "net": "通过当前 Target 发出 HTTP 请求，核验受管连接归属。",
    "sglang": "绑定 SGLang 推理、拓扑、故障控制、流与负载。",
    "vllm": "绑定 vLLM completions 协议、流与负载。",
    "streaming": "保留单个 SSE 活动，按需观察、取消或关闭。",
    "load": "生成小样本，后台调度并读取多请求负载，保存内存事实。",
    "observability": "采样所属资源及公开引擎指标，返回值与缺失原因。",
    "resource_control": "注册资源读取、限制和恢复操作，复用 HandleTable 保存原设置与恢复活动。",
    "_resource_backend": "解析目标 cgroup、物理 GPU 与私有网络接口，执行 Linux 资源控制并回读事实。",
}

CSS = """
:root{color-scheme:light;--ink:#203039;--accent:#006b69;--line:#cbd5d4}
*{box-sizing:border-box}html{scroll-padding-top:24px}body{margin:0;background:#f7f7f2;color:var(--ink);font:16px/1.65 system-ui,"Microsoft YaHei",sans-serif}
header{background:#12353a;color:white;padding:15px 4vw;display:flex;gap:28px;flex-wrap:wrap;align-items:center}header a{color:#d7f3e9}header strong{letter-spacing:.05em}
main{max-width:1540px;margin:auto;display:grid;grid-template-columns:215px minmax(0,1fr);gap:36px;padding:32px 30px 80px}aside{position:sticky;top:22px;align-self:start;max-height:90vh;overflow:auto;font-size:14px}aside a{display:block;padding:4px 0;text-decoration:none}article{min-width:0}
h1{font-size:38px;line-height:1.25;margin:0 0 20px}h2{font-size:25px;margin:42px 0 15px;border-top:2px solid #407977;padding-top:18px}h3{font-size:18px;margin:22px 0 10px}p{max-width:110ch}a{color:var(--accent);text-underline-offset:.2em}code,pre,.mono{font-family:Consolas,"Microsoft YaHei",monospace}code{font-size:.92em;overflow-wrap:anywhere}.lead{font-size:18px}.muted{color:#59706f;font-size:14px}.tablewrap{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px;background:white}th,td{text-align:left;vertical-align:top;border-bottom:1px solid var(--line);padding:10px 12px}th{background:#e7efeb}td:first-child{min-width:90px}details{background:white;border:1px solid var(--line);padding:9px 13px;margin:12px 0}summary{cursor:pointer;overflow-wrap:anywhere}pre{font-size:13px;line-height:1.65;overflow:auto;padding:15px;background:#eef2ee;tab-size:4}.source{max-height:650px;padding:0}.source .line{display:block;padding:0 12px;min-height:1.65em}.line:target{background:#fff0ba}.ln{display:inline-block;width:5em;text-align:right;padding-right:1.5em;color:#607b7a;user-select:none;text-decoration:none}input{width:100%;font:inherit;padding:10px;border:1px solid #8ca9a5;background:white;margin:12px 0}.fields td{overflow-wrap:anywhere}.symbol:target{background:#fff0ba}.example{border-left:3px solid #428480;padding-left:17px}.steps td:nth-child(2){min-width:220px}.steps pre{max-width:75ch;white-space:pre-wrap;margin:7px 0}.small{font-size:13px}.schema{max-height:650px}footer{border-top:1px solid var(--line);margin-top:45px;padding-top:15px;color:#55706e}
@media(max-width:900px){main{display:block;padding:22px 16px}aside{position:static;max-height:none;margin-bottom:25px}aside a{display:inline-block;margin-right:15px}h1{font-size:30px}.steps td:nth-child(2){min-width:170px}}
@media print{header,aside,input{display:none}main{display:block;padding:0}body{background:white}.source,.schema{max-height:none}h2{break-after:avoid}}
"""
SCRIPT = """
function reveal(){const el=document.getElementById(decodeURIComponent(location.hash.slice(1)));if(!el)return;document.querySelectorAll('[hidden]').forEach(x=>x.hidden=false);for(let p=el;p;p=p.parentElement)if(p.tagName==='DETAILS')p.open=true;requestAnimationFrame(()=>el.scrollIntoView({block:'start'}));}
addEventListener('hashchange',reveal);addEventListener('load',reveal);
const search=document.getElementById('search');if(search)search.addEventListener('input',()=>{const q=search.value.trim().toLowerCase();document.querySelectorAll('[data-search]').forEach(el=>el.hidden=!el.dataset.search.includes(q));});
"""


def table(headers, rows, css=""):
    return '<div class="tablewrap"><table class="' + css + '"><thead><tr>' + ''.join(
        f'<th>{escape(h)}</th>' for h in headers) + '</tr></thead><tbody>' + ''.join(
        '<tr>' + ''.join(f'<td>{cell}</td>' for cell in row) + '</tr>' for row in rows) + '</tbody></table></div>'


def page(title, intro, sections, navigation):
    nav = ''.join(f'<a href="#{escape(key)}">{escape(label)}</a>' for key, label in navigation)
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)} · Reliability Harness</title><style>{CSS}</style></head><body>
<header><strong>Reliability Harness</strong><a href="class-diagrams.html">模块与操作接口</a><a href="sequence-diagrams.html">执行路径</a><a href="README.md">工程文档</a></header>
<main><aside>{nav}</aside><article><h1>{escape(title)}</h1><p class="lead">{intro}</p>
{''.join(sections)}<footer>由 <a href="../tools/render_interfaces.py">tools/render_interfaces.py</a> 从本仓库源码与内置操作注册表生成。运行 <code>python tools/render_interfaces.py</code> 同时更新两页并检查所有本地链接。</footer></article></main>
<script>{SCRIPT}</script></body></html>'''


def sources():
    modules, symbols = {}, {}
    for path in sorted((ROOT / "src/reliability_harness").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        module = path.stem
        modules[module] = {"path": path, "text": text, "lines": text.splitlines(), "symbols": []}

        class Index(ast.NodeVisitor):
            stack = []

            def visit_symbol(self, node):
                qualified = '.'.join([module, *self.stack, node.name])
                if isinstance(node, ast.ClassDef):
                    signature = 'class ' + node.name + '(' + ', '.join(ast.unparse(b) for b in node.bases) + ')'
                else:
                    signature = ('async ' if isinstance(node, ast.AsyncFunctionDef) else '') + 'def ' + node.name + '(' + ast.unparse(node.args) + ')'
                    if node.returns:
                        signature += ' -> ' + ast.unparse(node.returns)
                item = {"module": module, "name": qualified, "node": node, "signature": signature}
                symbols[qualified] = item
                modules[module]["symbols"].append(item)
                self.stack.append(node.name)
                self.generic_visit(node)
                self.stack.pop()

            visit_ClassDef = visit_symbol
            visit_FunctionDef = visit_symbol
            visit_AsyncFunctionDef = visit_symbol

        Index().visit(tree)
    return modules, symbols


def source_link(module, line, label=None, other=False):
    prefix = 'class-diagrams.html' if other else ''
    return f'<a href="{prefix}#L-{module}-{line}">{escape(label or f"{module}.py:{line}")}</a>'


def symbol_link(symbol, symbols, other=False):
    assert symbol in symbols, f"unknown source symbol: {symbol}"
    prefix = 'class-diagrams.html' if other else ''
    return f'<a class="mono" href="{prefix}#s-{symbol}">{escape(symbol)}</a>'


def catalog():
    result = {}
    for adapter in ('http', 'sglang', 'vllm'):
        registry = Registry(adapter)
        register_kernel(registry)
        net.register(registry)
        observability.register(registry)
        resource_control.register(registry)
        engine_operations.declare(registry)
        if adapter != 'http':
            {'sglang': sglang, 'vllm': vllm}[adapter].register(registry)
        registry.freeze()
        result[adapter] = registry
    return result


def interfaces(modules, symbols, registries):
    overview = '<section id="overview"><h2>源码范围与阅读入口</h2><p>接口目录覆盖 <code>src/reliability_harness/*.py</code> 的全部模块、类、方法与嵌套函数。签名与行号取自 Python AST；完整源码可在每个模块末尾展开。操作契约取自实际 Registry，保留原始标识符与 JSON Schema。</p>'
    overview += table(['模块', '职责', '符号 / 行数'], [[f'<a href="#m-{m}"><code>{m}.py</code></a>', escape(DESCRIPTIONS.get(m, '见本模块源码。')), f'{len(v["symbols"])} / {len(v["lines"])}'] for m, v in modules.items()]) + '</section>'
    sections = [overview, '<section id="modules"><h2>逐模块接口与源码</h2><label for="search">查找模块、类或函数</label><input id="search" type="search" placeholder="例如 Load、_Executor、resources_sample">']
    for module, info in modules.items():
        key = ' '.join([module, *[s['name'] for s in info['symbols']]]).lower()
        body = f'<section id="m-{module}" data-search="{escape(key)}"><h3><code>{module}.py</code></h3><p>{escape(DESCRIPTIONS.get(module, ""))} <a href="../src/reliability_harness/{module}.py">打开源码文件</a></p>'
        rows = []
        for item in info['symbols']:
            node = item['node']
            decorators = ', '.join('@' + ast.unparse(d) for d in node.decorator_list)
            text = f'<span id="s-{item["name"]}" class="symbol"><code>{escape(item["signature"])}</code></span>'
            if decorators:
                text += f'<div class="muted"><code>{escape(decorators)}</code></div>'
            rows.append([text, source_link(module, node.lineno), escape(ast.get_docstring(node) or '')])
        if rows:
            body += table(['实际定义', '位置', '源码 docstring'], rows)
        for item in info['symbols']:
            if not isinstance(item['node'], ast.ClassDef):
                continue
            rows, seen = [], set()
            for node in ast.walk(item['node']):
                if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    name = node.target.id
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    attrs = [a for target in targets for a in ast.walk(target) if isinstance(a, ast.Attribute) and isinstance(a.value, ast.Name) and a.value.id == 'self']
                    if not attrs:
                        continue
                    name = ', '.join('self.' + a.attr for a in attrs)
                else:
                    continue
                if name in seen:
                    continue
                seen.add(name)
                rows.append([f'<code>{escape(name)}</code>', f'<code>{escape(ast.unparse(node))}</code>', source_link(module, node.lineno)])
            if rows:
                body += f'<details><summary>{escape(item["name"])} · 源码声明或赋值的成员</summary>' + table(['成员', '声明 / 首次赋值', '位置'], rows, 'fields') + '</details>'
        lines = ''.join(f'<span class="line" id="L-{module}-{n}"><a class="ln" href="#L-{module}-{n}">{n}</a>{escape(line)}</span>' for n, line in enumerate(info['lines'], 1))
        body += f'<details><summary>{module}.py · 完整源码（{len(info["lines"])} 行）</summary><pre class="source">{lines}</pre></details></section>'
        sections.append(body)
    sections.append('</section>')
    operations = '<section id="operations"><h2>内置 operation 契约与绑定</h2><p>下列输入、输出和完成条件来自内置注册表。<code>http</code>、<code>sglang</code>、<code>vllm</code> 三列展示实际 handler 或 <code>unavailable</code>。安装包可以通过 <code>reliability_harness.operations</code> 与 <code>reliability_harness.adapters</code> 增加操作；部署所用完整目录由 <code>reliability-harness operations --template PATH</code> 导出。</p>'
    for definition in registries['http'].definitions():
        ident = definition['operation_id']
        operations += f'<details id="op-{ident}"><summary><code>{escape(ident)}</code></summary><p>{escape(definition["completion"])}</p>'
        bindings = []
        for adapter, registry in registries.items():
            op = registry.resolve(ident)
            handler = op.handler
            name = None if handler is None else handler.__module__.split('.')[-1] + '.' + handler.__qualname__.replace('.<locals>', '')
            bindings.append([f'<code>{adapter}</code>', f'<code>{escape(op.implementation["id"])}</code>', symbol_link(name, symbols) if name else '<code>unavailable</code>'])
        operations += table(['operation_adapter', 'implementation.id', 'handler'], bindings)
        for key in ('input_schema', 'output_schema'):
            operations += f'<h3><code>{key}</code></h3><pre class="schema">{escape(json.dumps(definition[key], ensure_ascii=False, indent=2))}</pre>'
        operations += '</details>'
    sections.append(operations + '</section>')
    return page('模块、类型与操作接口', '从原始函数签名、实际数据成员和 operation 契约审阅代码；每个入口均可跳到带行号的完整源码。', sections, [('overview', '模块目录'), ('modules', '接口与源码'), ('operations', 'operation 契约')])


PATHS = [
    ('entry', 'CLI 与 Python 入口', 'CLI 的整组用例在启动目标前完成编译；Python API 每次 run 先编译本例，再申请目标。', [
        ('cli.main', 'args = parser.parse_args', '解析 run、validate、operations、replay；validate 与 operations 读取模板和操作库，但不初始化服务。'),
        ('cli._run', 'env = Environment.from_file', '读取一次模板，并按 operation_adapter 装配本次注册表。'),
        ('api.default_registry', 'register_kernel(registry)', '登记内核、网络、资源与引擎契约，载入已安装操作扩展，再绑定所选引擎，最后冻结注册表。'),
        ('batch.prepare_cases', 'plan, bindings = build', '按提交顺序编译所有用例；任一用例编译失败，后续 Harness 构造不发生。'),
        ('planning.build', 'operation_id = task["operation_id"]', '校验 YAML、流程依赖、静态参数与引用；resolve 得到该次构建的 Operation 副本。'),
        ('api.Harness.start', 'env = Environment.from_file', '同步 Python 入口同样读取部署并构造 Harness；run(case_yaml) 再调用 planning.build。'),
        ('api.Harness.__init__', 'environment.initialize()', '会话持有事件循环、互斥锁与句柄表，初始化部署。'),
    ]),
    ('deployment', '模板、提交选择与受管目标', '部署模板属于会话。launch.git_commit 选择已准备的源码路径；启动前核验实际提交。网络隧道由运行 Harness 的外部连接方式提供。', [
        ('environment.Environment.from_file', 'content = path.read_bytes()', '按原始模板字节记录 SHA-256；有 git_commit 时一并保存到 deployment。'),
        ('environment.Environment.__init__', 'return value.replace', '把 launch.cwd、argv、env 中的 {git_commit} 展开为完整提交号。'),
        ('environment.Environment._start', 'spawned = await target.scope(', '解析借用容器及服务端点，创建 Target，并在声明 argv 时启动受管进程组。'),
        ('environment.Target.scope', 'source = Path(__file__)', '把 _linux_scope.py 通过标准输入交给当前主机 Python 或 docker exec；传入 pgid、token 和动作参数。'),
        ('_linux_scope.execute', 'if commit := args.get', 'spawn 在启动前读取 Git HEAD 或构建标记；与指定提交不符即失败，然后创建独立进程会话并返回 pgid。'),
        ('environment.Environment._wait_ready', 'while time.monotonic()', '检查受管组仍存活，再向 ready.path 请求预期状态码，直到成功或超时。'),
        ('environment.Environment.ensure', 'fresh = policy', 'require_ready 复用目标；restart 与 isolated 按既定策略释放、重新启动。首例复用刚完成初始化的目标。'),
    ]),
    ('execution', '一次任务、循环与并行', '流程决定什么时候调用操作；操作返回的数据进入执行事实。超时、重试和可见范围均由现有执行器处理。', [
        ('api.Harness._run_plan', 'ensure = self._first_ensure', '目标锁内先清理遗留客户端，再依据 engine_policy 取得 Target，为本例建立 HandleTable。'),
        ('execution.execute', 'return await _Executor', '建立 _Executor，携带 plan、bindings、target 与本例句柄表。'),
        ('execution._Executor.walk', 'if isinstance(node, str)', '按任务名、顺序数组、parallel、repeat、for_each 或 if 分派。'),
        ('execution._Executor.parallel', 'local.merge(await jobs[pred])', '分支等待各自声明的 needs，合并前驱可见事实；全部分支收束后再合并到外层。'),
        ('execution._Executor.loop', 'scope.slots[col, entered]', '每次进入轮次预留 rounds 槽位，执行主体并判断 until；for_each 在本轮设置 item。'),
        ('execution._Executor.task', 'run["arguments"] =', '解析当前作用域的引用，验证实际入参，按 retries 执行；成功输出写入 runs 与相应 rounds。'),
        ('execution._Executor.attempt', 'lease = _AttemptHandles', '每次尝试创建有期限的句柄租约和 RunContext，调用冻结绑定的 handler。'),
        ('execution._Executor.attempt.invoke', 'return await op.handler', '将入参副本交给 handler；返回或异常后租约立即失效。'),
        ('execution._output_snapshot', 'saved = json.loads', '成功输出复制为 JSON 并校验 output_schema；非法输出记作 invalid_output。'),
    ]),
    ('load', '后台负载与并行采样', '一次 start 建立内存活动，后台请求立即读取 SSE。流程可以继续调用采样操作；collect 等待结束后返回普通 JSON 事实。', [
        ('load.bind.start', 'load = Load(', '按引擎选择模型，创建 Load 并在本例 HandleTable 登记 close；返回 handle_id 与计划时间。'),
        ('load.Load.__init__', 'self.requests =', '生成全部计划请求记录，保存单调时钟并启动后台 run 任务。'),
        ('load.Load.run', 'if len(self.active)', '按绝对 scheduled_at 调度。到达并发上限的请求保留为 concurrency_limit，不改写到达计划。'),
        ('load.Load.request', 'await asyncio.wait_for', '生成输入文本，记录 sent_at，对连接与完整流读取应用逐请求超时。'),
        ('load.receive', 'data = await stream._event()', '复用实际协议解析器，持续记录 rid、HTTP 状态、token 计数、输出时间及结束原因。'),
        ('load.status', 'return ctx.handles', '流程可读取 inflight、completed_count 与最老在途请求年龄；请求继续在后台读取。'),
        ('observability.resources_sample', 'await ctx.target.scope', '流程中的资源采样使用同一 Target，操作输出由当前 TaskRun 保存。'),
        ('load.stop', 'load.stopped.set()', '仅停止后续发送；已经发送的请求继续到结束或各自超时。'),
        ('load.collect', 'await asyncio.shield', '等待调度与在途请求完成，返回逐请求数组，移除活动句柄。'),
        ('load.Load.close', 'self.task.cancel()', '若用例中止或未 collect，句柄清理取消后台任务与在途请求，并等待连接释放。'),
    ]),
    ('resources', '资源与公开指标采样', '采样以本次 Target 的所属进程和声明的资源范围为输入。原始值、来源和错误随操作输出返回；数据计算由 kernel.transform 执行。', [
        ('observability.process_sample', 'return await ctx.target.scope', 'harness.process.sample 调用 resources，返回逐进程 PID/start_time、RSS、FD、线程及合计。'),
        ('observability.resources_sample', 'await ctx.target.scope', 'harness.resources.sample 把资源范围参数交给 resource_details，并记录 Harness 时钟下的采样起止时间。'),
        ('_linux_scope.execute', 'if action == "resource_details"', '在目标 PID 命名空间获取进程组成员并核验归属，再进入具体采样。'),
        ('_linux_scope.sample_resource_details', 'metrics = dict.fromkeys', '初始化指标为空；收集所属进程、cgroup、存储、网络和设备计数，保存 sources 与 errors。'),
        ('observability.bind_metrics.sample', 'response = await net.http_request', 'inference.metrics 读取 /metrics，根据所选引擎提取 running、waiting、kv_used_ratio。'),
        ('observability.parse_gauges', 'result = {key:', '保留各条序列的 labels 与 value；缺少的序列保持空数组。'),
        ('operations._transform', 'values = list', 'kernel.transform 对入参 value 执行给定 jq，要求恰好返回一个 JSON 值；函数自身没有评分规则。'),
    ]),
    ('resource-control', '资源读取、临时限制与恢复', 'harness.resource.* 共用当前 Target 与 HandleTable。控制操作保存原设置、返回实际事实；负载强度、持续时间和生效判据由用例决定。下列路径同时列出正常恢复与取消或失败后的清理位置。', [
        ('api.default_registry', 'resource_control.register(registry)', '在引擎适配器绑定前登记通用资源操作；http、sglang、vllm 使用相同 handler。'),
        ('resource_control.register', 'registry.add("harness.resource.read"', '发布 read、limit、restore 的输入和输出 Schema；limit 使用核数、字节、MHz 或 bit/s。'),
        ('resource_control.read', 'return await controller.read()', 'read 解析选择参数并取得快照，不创建活动句柄，也不改变资源设置。'),
        ('_resource_backend.ResourceController._resolve', 'if self.target.pgid is None', '要求受管且显式独占的目标；核对容器身份和非根 cgroup，网络控制拒绝本机、host 与共享容器网络。'),
        ('_resource_backend.ResourceController.read', 'scope =', '读取设置、资源计数和设备状态，随后取得服务成员身份；scope 保存实际控制范围。'),
        ('_resource_backend.ResourceController._devices', 'if not ids:', 'read 未传 GPU 时从目标 leader 的显式可见设备集合发现，规范化为物理 UUID；当前工作频率不表示原锁频策略。'),
        ('resource_control.limit', 'before = await controller.read()', '修改前读取原状态，构造 _Lease，再把恢复函数登记到现有 HandleTable。'),
        ('resource_control._Lease.__init__', 'self.before = deepcopy(before)', '深拷贝原快照并持有同一 controller；锁、关闭标记和保存结果用于串行恢复。'),
        ('resource_control._Lease.apply', 'return await _settle', '在锁内应用限制，关闭后的活动不再允许修改。'),
        ('_resource_backend.ResourceController.apply', 'await self._resolve(require_alive=True)', '按资源写入 CPU quota、页对齐 memory.high、受支持 GPU 频点或新 TBF，随后读取 after；GPU 接受值与实际 clock 分别保存。'),
        ('_resource_backend.ResourceController._write_cgroup', 'if all(os.access', '可写时直接写目标控制文件；否则容器目标使用只挂载该 cgroup 的一次性 helper，写入后核对实际值。'),
        ('resource_control._settle', 'return await asyncio.shield(task)', '取消时等待已开始的修改或恢复完成，再传播取消，避免恢复完成后仍有迟到写入。'),
        ('resource_control.limit', 'except BaseException:', '应用或写后观测失败时，先调用 lease.close 尝试恢复，再报告失败。'),
        ('resource_control.restore', 'result = await lease.close()', '显式撤压从 handle_id 取得原 _Lease；只有关闭成功后才从 HandleTable 移除。'),
        ('resource_control._Lease.close', 'async with self.lock:', '恢复与应用串行；已关闭对象直接返回保存结果，尚未关闭时进入 _restore。'),
        ('resource_control._Lease._restore', 'finally:', '即使撤压前读取失败也尝试恢复原设置；成功结果保留 before/after，失败活动留待清理重试。'),
        ('_resource_backend.ResourceController.restore', 'await self._resolve()', '恢复原 cgroup 文本、显式 GPU restore_clock 或仅移除本句柄的 TBF；回读设置并返回恢复事实。'),
        ('execution.HandleTable.close_all', 'for key, (_, close)', '用例结束时逆登记顺序关闭遗留活动；失败项以 handle_close_failed 保留，并由会话继续处理。'),
    ]),
    ('streams', '单条流与网络归属', 'stream.* 保持按需读取的操作契约。它与后台负载共用网络和协议解析代码，但各自拥有活动句柄。', [
        ('streaming.start', 'connection = AsyncExitStack()', 'SGLang 打开 /generate，收到有效 SSE 响应后登记 GenerationStream。'),
        ('vllm.start', 'first = await stream._event()', 'vLLM 先发现唯一模型，打开 /v1/completions 并读到首事件的请求 ID 后登记 CompletionStream。'),
        ('net.open_response', 'async def verify_peer', '受管目标在 HTTP 请求发出前核验连接端点属于该目标进程组。'),
        ('streaming.await_tokens', 'return await ctx.handles', '按 handle_id 调用 observe(min_tokens)，读到阈值或终态后返回观测。'),
        ('streaming.GenerationStream.observe', 'data = await self._event()', '逐事件解析累计 token、ID、一致性与终态，区分 EOF 与 [DONE]。'),
        ('streaming.abort', 'return await net.http_request', 'SGLang 发送 /abort_request 控制请求；操作返回 HTTP 回执。'),
        ('streaming.collect', 'result = await ctx.handles', '从原流继续读到结束，随后关闭连接并移除句柄。'),
    ]),
    ('control', '拓扑、控制请求与进程信号', 'SGLang 操作分别返回请求回执、拓扑状态与实际信号投递事实。调用顺序和终态条件取自用例。', [
        ('sglang.submit_scale_down', 'request_id =', '生成本次 request_id，发送缩容请求，分别返回发送 ID 与服务回显 ID。'),
        ('sglang.wait_topology', 'await poll_topology', '按 states、可选 request_id 和等待时长组织拓扑轮询。'),
        ('sglang.read_topology', 'await net.http_request', '读取公开状态端点，核对结构后返回按 rank 标识的状态与请求相关字段。'),
        ('sglang.kill_group', 'workers =', '在所属 scheduler 中选择指定 dp_rank 的全组成员，逐个请求 signal_process。'),
        ('_linux_scope.signal_process', 'if group_member', '投递前复核 PID 身份、pgid、标题、start_time 与所属标识；仅对匹配成员发信号。'),
    ]),
    ('result', '结果、重放与释放', '任务输出先保存在内存记录中。用例结束时判定，CLI 随后归档；重放只读取原有执行事实。', [
        ('execution._Executor.run', 'close_errors = await', '流程结束时清理本例所有活动，构造 runs、rounds、error 与 criteria。'),
        ('execution.HandleTable.close_all', 'for key, (_, close)', '逆登记顺序关闭活动；清理失败的句柄保留，交由会话再次处理。'),
        ('api.Harness._result', 'record["deployment"]', '附加本次部署摘要，然后 evaluate 原用例判据。'),
        ('evaluation.evaluate', 'for name, expression', '逐项保存 criterion_results，返回 true、false 或 null；Benchmark 消费此结果计分。'),
        ('cli._run', 'validators()["result"].validate', '先验证结果 Schema，再把本例 JSON 写到输出位置，并保存会话汇总。'),
        ('evaluation.replay', 'copy = deepcopy', '复制已有 result，使用 record.criteria 与原 runs/rounds 重新求值。'),
        ('api.Harness.close', 'self._finish_clients()', '等待已接受调用完成，先收束客户端，再 release 环境，最后关闭事件循环。'),
        ('environment.Environment.release', 'for sig, seconds', '先 SIGTERM，再按需要 SIGKILL；确认进程组为空，保留借用容器运行状态。'),
    ]),
]


def sequence(modules, symbols):
    sections = []
    for ident, title, intro, steps in PATHS:
        rows = []
        for number, (name, needle, explanation) in enumerate(steps, 1):
            item = symbols[name]
            node, module = item['node'], item['module']
            lines = modules[module]['lines']
            matches = [n for n in range(node.lineno, node.end_lineno + 1) if needle in lines[n - 1]]
            assert matches, f"source path no longer matches: {name}: {needle}"
            line = matches[0]
            snippet = '\n'.join(lines[line - 1:min(line + 3, node.end_lineno)])
            rows.append([str(number).zfill(2), symbol_link(name, symbols, True) + '<br>' + source_link(module, line, other=True), escape(explanation) + f'<pre>{escape(snippet)}</pre>'])
        sections.append(f'<section id="{ident}"><h2>{escape(title)}</h2><p>{escape(intro)}</p>' + table(['步骤', '实际执行位置', '动作与源码'], rows, 'steps') + '</section>')
    return page('实际执行路径', '按一次真实入口调用会经过的源码阅读部署、任务、负载、采样与判定。表中步骤说明控制流；代码片段、符号和行号直接取自当前文件。', sections, [(ident, title) for ident, title, _, _ in PATHS])


class Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids, self.links, self.stack = set(), [], []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if 'id' in attrs:
            assert attrs['id'] not in self.ids, f"duplicate id: {attrs['id']}"
            self.ids.add(attrs['id'])
        if 'href' in attrs:
            self.links.append(attrs['href'])
        if tag not in {'meta', 'input', 'br', 'hr', 'link', 'img'}:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        assert self.stack and self.stack.pop() == tag, f"unbalanced HTML: {tag}"


def verify(paths):
    parsed = {}
    for path in paths:
        parser = Links()
        parser.feed(path.read_text(encoding='utf-8'))
        parser.close()
        assert not parser.stack, f"unclosed HTML: {path}"
        parsed[path.resolve()] = parser
    for path, parser in parsed.items():
        for link in parser.links:
            url = urlsplit(link)
            if url.scheme or url.netloc:
                continue
            target = (path.parent / unquote(url.path)).resolve() if url.path else path
            assert target.is_file(), f"missing local link: {path}: {link}"
            if url.fragment and target in parsed:
                assert unquote(url.fragment) in parsed[target].ids, f"missing anchor: {path}: {link}"


def main():
    modules, symbols = sources()
    registries = catalog()
    paths = [ROOT / 'doc/class-diagrams.html', ROOT / 'doc/sequence-diagrams.html']
    documents = [interfaces(modules, symbols, registries), sequence(modules, symbols)]
    for path, content in zip(paths, documents):
        path.write_text(content, encoding='utf-8', newline='\n')
    verify(paths)
    print(f"Rendered and checked {len(paths)} HTML pages: {len(modules)} modules, {len(symbols)} symbols, {len(registries['http'].definitions())} operations.")


if __name__ == '__main__':
    main()
