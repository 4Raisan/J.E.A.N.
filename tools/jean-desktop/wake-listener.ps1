param(
    [switch]$TerminateOnly,
    [switch]$BargeIn,
    [double]$MinConfidence = 0.0
)
$ErrorActionPreference = 'Stop'
$engine = $null
$wake = $false
if ($MinConfidence -le 0.0) {
    $MinConfidence = if ($BargeIn) { 0.82 } else { 0.70 }
}
try {
    Add-Type -AssemblyName System.Speech
    $engine = [System.Speech.Recognition.SpeechRecognitionEngine]::new()
    if ($BargeIn) {
        [string[]]$phrases = @('Jean', 'Hey Jean', 'Stop Jean', 'Jean stop', 'Jean terminate')
    } else {
        $names = [string[]]@('Jean', 'Dean', 'Gene', 'G', 'Gee')
        [string[]]$phrases = @()
        if (-not $TerminateOnly) {
            $phrases += $names + @($names | ForEach-Object { "Hey $_" })
        }
        $phrases += 'Jean terminate'
    }
    $builder = [System.Speech.Recognition.GrammarBuilder]::new()
    $builder.Culture = $engine.RecognizerInfo.Culture
    $builder.Append([System.Speech.Recognition.Choices]::new($phrases))
    $engine.LoadGrammar([System.Speech.Recognition.Grammar]::new($builder))
    $engine.SetInputToDefaultAudioDevice()
    Write-Output 'READY'
    [Console]::Out.Flush()
    if ($BargeIn) {
        while ($true) {
            $result = $engine.Recognize()
            if ($null -ne $result -and $result.Confidence -ge $MinConfidence) {
                $clean = ($result.Text -replace "\s+", " ").Trim()
                Write-Output ("HEARD {0:F2} {1}" -f $result.Confidence, $clean)
                [Console]::Out.Flush()
            }
        }
    } else {
        while (-not $wake) {
            $result = $engine.Recognize()
            $wake = $null -ne $result -and $result.Confidence -ge $MinConfidence
        }
    }
} catch {
    [Console]::Error.WriteLine($_.Exception.GetBaseException().Message)
    exit 1
} finally {
    if ($null -ne $engine) {
        $engine.Dispose()
    }
}
if ($wake) {
    if ($result.Text -eq 'Jean terminate') { Write-Output 'TERMINATE' }
    else { Write-Output 'WAKE' }
}
