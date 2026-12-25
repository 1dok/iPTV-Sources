# IPTV-Sources · channel-whitelist

仅用于 `work/channel-whitelist` 分支。频道白名单在合并之前按原始频道标题执行，未知频道默认拒绝。

## 频道范围
- CCTV-1 至 CCTV-17，以及 CCTV-5+。
- 中国大陆省级卫视。
- **深圳卫视明确纳入「中国大陆 · 卫视」**，是市级台排除规则的显式例外。
- 香港、澳门、台湾频道。
- 排除其他大陆市县地方频道、CGTN、兵团卫视、星空卫视及其他未列入白名单的频道。

## 输出
成功完成线路检测后生成 `data/output/` 下的：
`cctv.m3u`、`mainland-satellite.m3u`、`hk-macau-taiwan.m3u`、`all.m3u`。

EPG 仅在显示名称也通过白名单且类别一致时补充台标，不改变频道准入结论。

## 运行
需要 Python 3.11 和 FFmpeg/FFprobe。

```bash
pip install -r requirements.txt
python main.py --dry-run
python main.py
```

`--dry-run` 只采集和筛选，不检测线路、不生成播放列表。`--no-check` 不能用于正式发布。

Docker 使用当前检出代码本地构建，不拉取上游镜像：

```bash
docker compose build
docker compose run --rm iptv-sources
```

`run_and_push.sh` 只允许 `work/channel-whitelist` 分支，执行本地编译、测试和构建，不会推送 Git。Actions 仅验证及构建，不推送镜像。

多个输出文件先暂存并全部校验，再逐个替换；多文件替换不是单一原子事务。单元测试不代表真实线路播放验证。
