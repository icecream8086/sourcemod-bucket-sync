# 下载完整性 / 崩溃一致性

目标：**宁可不续传，也不把损坏的 VPK rename 成正式地图。**

## 1. 分片断点不再盲信 bitmap

`.part.bitmap` 只是提示，真正决定能否跳过某个分片的是：

```text
<target>.part.sha256
```

格式：

```text
magic "BSH1" (4)
chunk_size  (u64 LE)
chunk_count (u64 LE)
chunk_count * 32-byte SHA-256
```

写入顺序：先写 chunk 数据 → 计算该 chunk SHA-256 → 持久化 digest 文件 → 最后置 bitmap。
恢复时：

1. 读 digest 文件；bitmap 只作提示；
2. 对每个“bitmap 已标记 **或** digest 非空”的分片 **重新 pread 并算 SHA-256**；
3. digest 匹配则确保 bitmap 置位（崩溃落在 digest 写完、bitmap 未置位之间时重建进度）；
4. 不一致或 digest 文件缺失/损坏 → 该分片重新下载；
5. digest 文件与 bitmap 任一不匹配都按“不可信”处理，不会跳过。

因此：进程崩溃/断电后，最多重下若干分片，不会把半写分片当成完整分片。

## 2. 下载完成后校验

1. `fsync` 数据文件；
2. **总是**计算并记录完整 SHA-256；
3. 配置了 `sha256` 时强校验，不匹配则保留旧目标并删除断点，下轮重下；
4. `.vpk` 目标先做结构校验，再原子 rename：
   - magic/version/header；
   - tree size 与文件边界；
   - 目录字符串与 entry 边界；
   - embedded entry `offset+length <= file_size`；
   - tree terminator。
5. 只有以上都通过才 `rename(.part, target)`。

## 3. 明确的边界

- VPK 结构校验不做**每个 entry 的 CRC32**（需要额外全量扫描）；
- 不校验外部 VPK 分卷（`archive index != 0x7fff`）；
- 没有远端 ETag/MD5 时，只能保证“下载字节内部一致 + VPK 结构合法”，不能证明源对象本身正确；
- 旧版本留下的 `.bitmap` 没有 `.sha256` 时会整文件重下，这是有意的安全选择。

## 4. 测试

- `tests/test_vpk.cpp`：合法 VPK、截断 VPK；
- `tests/test_downloader.cpp`：构造部分 `.part` + bitmap + digest，验证 resume 后内容一致、sidecar 清理；
- 全部 13 个测试通过。
