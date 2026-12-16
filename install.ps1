# Installs CessAnime or updates it, then starts it. The same as running CessAnime-Setup.exe by hand.
# The Update button of the old Python version runs this too: that is how those installations become the real program.
& {
    $ErrorActionPreference = "Stop"
    $ProgressPreference = "SilentlyContinue"  # the progress bar makes the download many times slower
    $setup = Join-Path $env:TEMP "CessAnime-Setup.exe"
    Write-Host ">> Downloading CessAnime (about 60 MB)" -ForegroundColor Magenta
    Invoke-WebRequest "https://github.com/JanGHub/cessanime/releases/latest/download/CessAnime-Setup.exe" -OutFile $setup -UseBasicParsing
    Write-Host ">> Installing. CessAnime opens when it is done, from then on use the Start menu." -ForegroundColor Magenta
    $options = @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
    if ($env:ANI_GUI_NO_SHORTCUT) { $options += "/MERGETASKS=!desktopicon" }  # an update: don't bring a deleted desktop icon back
    $p = Start-Process $setup $options -PassThru
    $null = $p.Handle  # without this the exit code gets lost
    $p.WaitForExit()  # not -Wait: that would also wait for CessAnime itself, which the setup starts
    if ($p.ExitCode) { throw "The setup stopped with code $($p.ExitCode)." }
}
