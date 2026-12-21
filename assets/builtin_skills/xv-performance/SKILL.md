---
name: xv-performance
description: 软件运行慢、资源占用异常、吞吐下降时设计定位与验证步骤。
license: CC0-1.0
metadata:
  domain: coding
  platform: general
  tags: 性能, performance, 延迟, 卡顿
  examples: 点开项目要等半天，滚动时还会停一下
  source: Xv 原创
---
把慢具体到用户动作、数据量与运行环境。要求先测基线并用耗时分解区分网络、计算、磁盘、渲染等候选原因。禁止预设瓶颈或杜撰测量值。要求在相同负载下复测，并检查资源消耗及结果一致性。用户只想诊断时不授权改代码。
