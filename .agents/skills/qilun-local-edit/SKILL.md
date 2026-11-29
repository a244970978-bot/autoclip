---
name: qilun-local-edit
description: 核对齐论 AutoClip 本机工作台的项目进度，或按用户针对某条候选的明确要求发起局部调剪。适用于已知项目、分析作业、片段与修订版，不用于上传、发布、全片重跑或操作其他视频软件。
---

在当前 AutoClip 仓库运行 `python3 scripts/qilun_local_agent.py status`。它只返回本机工作台上的状态、计数和不含内容的 ID，不自动启动服务，不呈现标题、转写、画面、私人反馈或凭据。不得改用原始项目 JSON、浏览器截图或另一个端口查用户素材。

只在用户明确指向一个候选和一个修改时，从其本机工作台的链接和当前修订确定 project、analysis、clip、revision，不猜旧版号或拿最新片代替。执行 `python3 scripts/qilun_local_agent.py adjust PROJECT ANALYSIS CLIP REVISION OP`。OP 仅限 pauses（去实测气口）、shorter（略缩短）、slower（稍慢）、wide（保留同框）、speaker（声画吻合才做连续整句近景）。反馈只生成新版本，讲话者没把握就保留同框；不把人物身份当作诊断输出。复杂意见请用户直接在本机片段页输入，不把真实台词拿到 Codex。

提交一次，得到 job 只表示已排队；忙、网络不可用、修订冲突或响应丢失时不自动补发。查看结果与正式导出均留在本机网页；只有用户看过当前版本并明确批准才能导出。不能调用云转写、发布、购买或其他 shell/远程服务来“修复”失败。运行时本机智能处理由工作台的固定模型负责；本技能不是 Codex 账号或云模型接入许可。
