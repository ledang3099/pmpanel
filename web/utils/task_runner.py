# coding: utf-8

# ---------------------------------------------------------------------------------
# PM-Linux面板
# ---------------------------------------------------------------------------------
# Licensed under the Apache License 2.0. See LICENSE and NOTICE.
# ---------------------------------------------------------------------------------

# ---------------------------------------------------------------------------------
# 后台任务(安装/卸载/更新插件等)的执行与日志
#
# 任务命令是一串 shell 命令(如 "cd 插件目录 && bash install.sh install 5.7 && 记录指纹")。
# 以前直接拼成 "命令 > 日志 2>&1", 重定向只作用于最后一个 && 命令, 安装脚本本身的输出
# 全部丢失, 进度窗口一直空白, 失败了也看不到原因。这里把整串命令的输出都写进日志,
# 并在命令失败时追加一行带退出码的失败提示。
# ---------------------------------------------------------------------------------

import os
import subprocess

FAIL_MARK = '|-任务执行失败'


def run_logged(cmdstring, log_file, timeout=None):
    """在 bash 中执行任务命令, stdout/stderr 实时写入 log_file(覆盖旧内容)。

    stdin 接 /dev/null, 避免安装脚本等待输入而卡住。返回退出码; 超时返回 124。
    """
    with open(log_file, 'w') as fp:
        try:
            proc = subprocess.run(['/bin/bash', '-c', cmdstring],
                                  stdin=subprocess.DEVNULL, stdout=fp,
                                  stderr=subprocess.STDOUT, timeout=timeout)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            code = 124
        except OSError as e:
            fp.write('%s\n' % e)
            code = 127
    if code != 0:
        with open(log_file, 'a') as fp:
            if code == 124 and timeout:
                fp.write('\n%s: 超过 %s 秒未完成\n' % (FAIL_MARK, timeout))
            else:
                fp.write('\n%s(退出码 %s), 请查看上面的输出\n' % (FAIL_MARK, code))
    return code
