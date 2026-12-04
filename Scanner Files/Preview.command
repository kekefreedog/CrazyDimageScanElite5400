#!/bin/zsh
if [[ $# -eq 0 && -t 0 && -t 1 ]]; then
    exec "${0:A:h:h}/CrazyDimageScanElite5400.command" preview 1 --prompt-holder
fi
exec "${0:A:h:h}/CrazyDimageScanElite5400.command" preview "$@"
