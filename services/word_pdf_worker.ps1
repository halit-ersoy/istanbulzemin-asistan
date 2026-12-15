param(
    [Parameter(Mandatory = $true)][string]$RequestPath,
    [Parameter(Mandatory = $true)][string]$ResponsePath
)

$ErrorActionPreference = 'Stop'
$word = $null
$document = $null
$response = @{ ok = $false }
$optionsBefore = @{}

try {
    $request = Get-Content -LiteralPath $RequestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $word = New-Object -ComObject Word.Application
    $word.AutomationSecurity = 3
    if ([int]$word.AutomationSecurity -ne 3) { throw 'Word makro guvenligi dogrulanamadi.' }
    $word.Visible = $false
    $word.DisplayAlerts = 0
    foreach ($name in @('UpdateLinksAtOpen', 'UpdateLinksAtPrint', 'UpdateFieldsAtPrint')) {
        $optionsBefore[$name] = $word.Options.$name
        $word.Options.$name = $false
    }
    # ConfirmConversions=false, ReadOnly=true, AddToRecentFiles=false.
    $document = $word.Documents.Open([string]$request.source_path, $false, $true, $false)
    $document.ExportAsFixedFormat([string]$request.output_path, 17, $false)
    $response.ok = $true
}
catch {
    $response.error = $_.Exception.Message
}
finally {
    if ($null -ne $document) {
        try { $document.Close(0) } catch {}
        try { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($document) } catch {}
    }
    if ($null -ne $word) {
        foreach ($name in $optionsBefore.Keys) {
            try { $word.Options.$name = $optionsBefore[$name] } catch {}
        }
        try { $word.Quit(0) } catch {}
        try { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($word) } catch {}
    }
}

[IO.File]::WriteAllText($ResponsePath, ($response | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
