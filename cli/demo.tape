# The `npx ratified demo` recording, for VHS 0.8 or newer (https://github.com/charmbracelet/vhs).
# Run `sh cli/record-demo.sh` from the repo root: it installs this checkout where npx finds it, then plays this.
Output demo.gif

Require npx

Set Shell "bash"
Set FontSize 15
Set Width 1400
Set Height 1000
Set Padding 24
Set TypingSpeed 60ms

Hide
Type "export PS1='$ ' && clear"
Enter
Show

Type "npx ratified demo"
Sleep 500ms
Enter
Wait+Screen@90s /npx ratified init/
Sleep 5s
