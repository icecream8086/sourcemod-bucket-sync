# SourceMod adapter 坑位清单

模板的 extension target 已经能编译；本文记录**真正接引擎时**最容易踩的坑。
目标：少 include、少依赖、少用全局，先能加载再谈功能。

## 1. 基类必须是 `SDKExtension`

```cpp
class MyExtension final : public SDKExtension { ... };
SMEXT_LINK(&g_MyExtension);
```

不要继承 `ISourceMod`。`ISourceMod` 是接口，不是扩展基类；在 SM1.12 下会因为
纯虚函数/ABI 不匹配编不过或加载崩。

## 2. 必须有 `src/smsdk_config.h`

至少：

```cpp
#define SMEXT_CONF_NAME        "My Extension"
#define SMEXT_CONF_DESCRIPTION "..."
#define SMEXT_CONF_VERSION     "1.0.0"
#define SMEXT_CONF_AUTHOR      "..."
#define SMEXT_CONF_URL         "..."
#define SMEXT_CONF_LOGTAG      "MYEXT"
#define SMEXT_CONF_LICENSE     "GPL"
#define SMEXT_CONF_DATESTRING  __DATE__
#define SMEXT_LINK(name)       SDKExtension *g_pExtensionIface = name;
```

模板的 `template_ext` target 已把 `src/` 加进 include path。

## 3. 注册 native 用 `sharesys->AddNatives`

```cpp
sp_nativeinfo_t g_Natives[] = {
    {"My_Native", Native_My},
    {nullptr, nullptr},
};
...
sharesys->AddNatives(myself, g_Natives);
```

没有 `CreateNative` 这个自由函数。

## 4. `SMEXT_CONF_METAMOD` 的副作用

- 定义它：`SDKExtension` 同时继承 `ISmmPlugin`，`SDK_OnMetamodLoad(ISmmAPI*)`
  才会被调用；可以拿 `GetCGlobals()`。
- 不定义：没有 `g_SMAPI`/`g_PLAPI`，`SDK_OnMetamodLoad` 不是虚函数。
- **普通 SourceMod 扩展不需要为了 `CGlobalVars` 去开它**：优先用
  `ISourceMod::AddGameFrameHook` / `ITimerSystem`，不要依赖 `gpGlobals`。
- 如果确实要 `CGlobalVars`：定义 `SMEXT_CONF_METAMOD`，实现
  `SDK_OnMetamodLoad`，并检查 `ismm->GetCGlobals()` 非空。

## 5. Timer 比 GameFrame 可靠

无玩家时 L4D2 会 hibernation，`AddGameFrameHook` 不一定跑；`ITimerSystem` 的
0.1 s timer 可以在空服继续 pump。

```cpp
sharesys->RequestInterface(SMINTERFACE_TIMERSYS_NAME,
                           SMINTERFACE_TIMERSYS_VERSION, myself,
                           (SMInterface **)&timersys);
timer = timersys->CreateTimer(this, 0.1f, nullptr, TIMER_FLAG_REPEAT);
```

`ITimedEvent::OnTimer` 返回 `Pl_Continue`；`SDK_OnUnload` 里 `KillTimer`。

## 6. 不要为了取 serial 去 include `baseentity.h`

`baseentity.h` 会拖进 `entitylist/entityoutput/collisionproperty/...`，在
SM1.12 头文件顺序下很容易炸。用 SourceMod 自己的路径：

```cpp
cell_t ref = gamehelpers->EntityToBCompatRef(entity);
int index = gamehelpers->ReferenceToIndex(ref);
CBaseHandle h(ref & ~(1 << 31));
int serial = h.GetSerialNumber();
```

需要 `#define SMEXT_ENABLE_GAMEHELPERS`，include `basehandle.h`/`ihandleentity.h`，
**不要**存 `CBaseEntity*` 跨帧。

## 7. `CGlobalVars::mapname` 是 `string_t`

不是 `const char*`。用：

```cpp
const char *map = STRING(gpGlobals->mapname);
```

`STRING` 来自 `string_t.h`（通常由 SDK 头间接包含）。

## 8. SDKHooks listener 的边界

```cpp
sharesys->RequestInterface(SMINTERFACE_SDKHOOKS_NAME,
                           SMINTERFACE_SDKHOOKS_VERSION, myself,
                           (SMInterface **)&sdkhooks);
sdkhooks->AddEntityListener(this);
```

`ISMEntityListener` 只有 `OnEntityCreated` / `OnEntityDestroyed`，**没有 OnSpawned**；
需要“已 spawn”语义时，在 Created 回调里直接标 Live，或另行 hook 引擎。

## 9. `ConCommand` 注册不要照抄 `g_SMAPI`

没有 `SMEXT_CONF_METAMOD` 时没有 `g_SMAPI`/`g_PLAPI`。模板不默认注册
`ConCommand`；需要时按 `sdkhooks` 的 `CONVAR_REGISTER(this)` 模式，或直接用
native + 插件命令，避免在扩展加载阶段注册失败。

## 10. 版本/ABI 门禁

- L4D2 用 SM1.12 头文件，`-DTEMPLATE_SM_API_MAX=8`；
- `check_abi` + `check_glibc` + 真实 `sm exts list`；
- 静态 libstdc++，不要动态把构建机 `CXXABI` 带进游戏服。

## 11. 日志不要在游戏线程同步写

`g_pSM->LogMessage` 用于少量启动/错误信息可以；文件日志不要直接在 entity callback
或每 tick 里 `fopen/fprintf`。

模板提供 `template_ext::AsyncLog`：

- 主线程只入队，文件 I/O 在 worker；
- 队列满 `discard_new`，不阻塞游戏线程；
- `Start` 只在加载阶段，`Stop` 在 `SDK_OnUnload`；
- worker 不调用 SourceMod/引擎 API。

详见 `docs/ASYNC-LOGGING.md`。不要直接调用全局 `spdlog::info()`：那是同步 sink。

## 运行期 API 安全规则（2026-11-30，下游实战）

### 不要引用全局 `engine`

`smsdk_ext.h` 里的 `extern IVEngineServer *engine;` 只在定义 `SMEXT_CONF_METAMOD`
的 target 中存在。普通 SourceMod 扩展引用它会在 `sm exts load` 时报：

```text
undefined symbol: engine
```

正确做法是从引擎模块取接口：

```cpp
CreateInterface(INTERFACEVERSION_VENGINESERVER, nullptr);  // "VEngineServer022"
```

注意版本宏是 **022**，手写 `"VEngineServer021"` 会拿到 null（且不会报错）。

### `GetEntityCount()` 不是活实体数

`IVEngineServer::GetEntityCount()` 返回 **edict 高水位 `num_edicts`**（`ED_Alloc` 维护），
只增不减，不能当"当前实体数/空闲槽"用。需要真实占用时用
`CGlobalEntityList::NumberOfEntities()`（`this+0x10018`，build-pinned，必须走 gamedata/版本校验）。

### 静态库 + 扩展

共享库允许未定义符号通过链接。若扩展依赖项目内的静态库（如 core/decide 层）：

- 静态库必须 `POSITION_INDEPENDENT_CODE ON`；
- 扩展必须显式 `target_link_libraries(ext PRIVATE core)`；
- 用 `TEMPLATE_ABI_UND_SYMBOL_PATTERN` 让 `check_abi` 在构建期拦住漏链。
