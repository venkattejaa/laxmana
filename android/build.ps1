# Builds the phone app with little memory. Tools live in %USERPROFILE%\Android.
$a = "$env:USERPROFILE\Android"
$env:JAVA_HOME = "$a\jdk-17"; $env:ANDROID_HOME = "$a\Sdk"; $env:GRADLE_USER_HOME = "$a\gradle-home"
Push-Location $PSScriptRoot
& "$a\gradle-9.6.0\bin\gradle.bat" assembleDebug --no-daemon --console=plain --max-workers=1 --priority low "-Pkotlin.compiler.execution.strategy=in-process" "-Dorg.gradle.jvmargs=-Xmx1200m -XX:MaxMetaspaceSize=512m"
$code = $LASTEXITCODE
Pop-Location
if ($code -eq 0) { "Built: $PSScriptRoot\app\build\outputs\apk\debug\app-debug.apk" }
exit $code
