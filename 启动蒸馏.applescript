on run
    set appPath to POSIX path of (path to me)
    set projectDir to do shell script "/usr/bin/dirname " & quoted form of appPath
    set launcher to projectDir & "/Start.command"
    do shell script "nohup " & quoted form of launcher & " >/tmp/蒸馏-launcher.log 2>&1 </dev/null &"
end run
