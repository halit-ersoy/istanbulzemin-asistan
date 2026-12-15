param(
    [Parameter(Mandatory = $true)][string]$RequestPath,
    [Parameter(Mandatory = $true)][string]$ResponsePath
)

$ErrorActionPreference = 'Stop'

function Initialize-ExcelOptions($application) {
    $transientCodes = @('800AC472', '80010001', '8001010A')
    $retryDelaysMs = @(250, 500, 1000, 2000, 3000, 3000, 0)
    foreach ($delayMs in $retryDelaysMs) {
        try {
            # No workbook may open until Excel confirms forced macro disabling.
            $application.AutomationSecurity = 3
            if ([int]$application.AutomationSecurity -ne 3) {
                throw 'Excel makro guvenligi dogrulanamadi. Calisma kitabi acilmadi.'
            }
            $application.Visible = $false
            $application.DisplayAlerts = $false
            $application.EnableEvents = $false
            $application.AskToUpdateLinks = $false
            return
        }
        catch {
            $current = $_.Exception
            $busyCode = $null
            while ($null -ne $current) {
                $code = '{0:X8}' -f [int]$current.HResult
                if ($code -in $transientCodes) {
                    $busyCode = $code
                    break
                }
                $current = $current.InnerException
            }
            if ($null -eq $busyCode) { throw }
            if ($delayMs -eq 0) {
                throw "Excel baslatma sirasinda mesgul kaldi (0x$busyCode). Calisma kitabi acilmadi. Lutfen tekrar deneyin."
            }
            Start-Sleep -Milliseconds $delayMs
        }
    }
}

function Get-ColLetter([int]$colNum) {
    $dividend = $colNum
    $name = ''
    while ($dividend -gt 0) {
        $modulo = ($dividend - 1) % 26
        $name = [char](65 + $modulo) + $name
        $dividend = [int][math]::Floor(($dividend - $modulo) / 26)
    }
    return $name
}

function Test-CellIsError($cell) {
    try {
        $txt = [string]$cell.Text
        if ($txt -match '^\s*#(REF!|DIV/0!|VALUE!|NAME\?|N/A|NUM!|NULL!|SPILL!|CALC!)\s*$') {
            return $true
        }
        $v2 = $cell.Value2
        if ($v2 -is [int] -or $v2 -is [long]) {
            if ($v2 -le -2146826200 -and $v2 -ge -2146826290) {
                return $true
            }
        }
    } catch {}
    return $false
}

function Resolve-Worksheet($wb, [string]$sheetName) {
    if (-not $sheetName) { return $null }
    foreach ($sh in $wb.Worksheets) {
        if ([string]$sh.Name -ceq $sheetName) { return $sh }
    }
    foreach ($sh in $wb.Worksheets) {
        if ([string]$sh.Name -ieq $sheetName) { return $sh }
    }
    throw "SHEET_NOT_FOUND:$sheetName"
}

function Get-CellSnapshot($sh, [string]$addr) {
    $c = $sh.Range($addr)
    $isErr = Test-CellIsError $c
    $valStr = ''
    try {
        if ($null -ne $c.Value2) { $valStr = [string]$c.Value2 }
    } catch {}
    return @{
        address       = [string]$c.Address($false, $false)
        row           = [int]$c.Row
        column        = [int]$c.Column
        formula       = [string]$c.Formula
        r1c1          = [string]$c.FormulaR1C1
        has_formula   = [bool]$c.HasFormula
        text          = [string]$c.Text
        value_str     = $valStr
        is_error      = $isErr
        number_format = [string]$c.NumberFormat
        merge_cells   = [bool]$c.MergeCells
        row_height    = [double]$sh.Rows.Item([int]$c.Row).RowHeight
        col_width     = [double]$sh.Columns.Item([int]$c.Column).ColumnWidth
    }
}

function Get-FormattingSignature($cell) {
    try {
        return @{
            number_format = [string]$cell.NumberFormat
            merge_cells   = [bool]$cell.MergeCells
            font_name     = [string]$cell.Font.Name
            font_size     = [double]$cell.Font.Size
            font_bold     = [bool]$cell.Font.Bold
            interior_color = [double]$cell.Interior.Color
        }
    } catch {
        return @{ number_format = [string]$cell.NumberFormat; merge_cells = [bool]$cell.MergeCells }
    }
}

function Get-WorkbookSnapshot($wb, [string]$focusSheet, [int]$scanStartRow, [int]$scanEndRow, [int]$maxCols, [array]$sentinelCells) {
    $sheetsMeta = @()
    for ($i = 1; $i -le $wb.Sheets.Count; $i++) {
        $sh = $wb.Sheets.Item($i)
        $shapeCount = 0
        $usedAddr = ''
        $printArea = ''
        $orientation = $null
        try { $shapeCount = [int]$sh.Shapes.Count } catch {}
        try { $usedAddr = [string]$sh.UsedRange.Address($false, $false) } catch {}
        try { $printArea = [string]$sh.PageSetup.PrintArea } catch {}
        try { $orientation = [int]$sh.PageSetup.Orientation } catch {}
        $sheetsMeta += @{
            index       = $i
            name        = [string]$sh.Name
            visible     = [int]$sh.Visible
            shapes_count = $shapeCount
            used_range  = $usedAddr
            print_area  = $printArea
            orientation = $orientation
        }
    }

    $namesMeta = @()
    for ($i = 1; $i -le $wb.Names.Count; $i++) {
        $nm = $wb.Names.Item($i)
        $namesMeta += @{
            name      = [string]$nm.Name
            refers_to = [string]$nm.RefersTo
        }
    }

    $vbCount = $null
    try { $vbCount = [int]$wb.VBProject.VBComponents.Count } catch {}

    $focusMeta = $null
    if ($focusSheet) {
        $fsh = Resolve-Worksheet $wb $focusSheet
        $ur = $fsh.UsedRange
        $usedLastRow = [int]($ur.Row + $ur.Rows.Count - 1)
        $usedLastCol = [int]($ur.Column + $ur.Columns.Count - 1)
        $effMaxCol = [math]::Min([math]::Max(1, $maxCols), [math]::Max(20, $usedLastCol))
        $effStart = [math]::Max(1, $scanStartRow)
        $effEnd = [math]::Min([math]::Max($effStart, $scanEndRow), [math]::Max($scanEndRow, $usedLastRow))

        $bandRows = @()
        $colWidths = @{}
        for ($c = 1; $c -le $effMaxCol; $c++) {
            $colL = Get-ColLetter $c
            $colWidths[$colL] = [double]$fsh.Columns.Item($c).ColumnWidth
        }

        $rowHeights = @{}
        $errorCells = @()
        $rowsToScan = New-Object 'System.Collections.Generic.List[int]'
        for ($r = $effStart; $r -le $effEnd; $r++) { $rowsToScan.Add($r) }
        $tailStart = [math]::Max(1, $usedLastRow - 6)
        for ($r = $tailStart; $r -le $usedLastRow; $r++) {
            if (-not $rowsToScan.Contains($r)) { $rowsToScan.Add($r) }
        }

        foreach ($r in $rowsToScan) {
            $rh = [double]$fsh.Rows.Item($r).RowHeight
            $rowHeights[[string]$r] = $rh
            $nonEmpty = @()
            $rowArr = $fsh.Range($fsh.Cells.Item($r, 1), $fsh.Cells.Item($r, $effMaxCol)).Formula
            for ($c = 1; $c -le $effMaxCol; $c++) {
                $rawVal = $rowArr.GetValue(1, $c)
                $fStr = if ($null -eq $rawVal) { '' } else { [string]$rawVal }
                if ($fStr -ne '') {
                    $cell = $fsh.Cells.Item($r, $c)
                    $tStr = [string]$cell.Text
                    $isErr = Test-CellIsError $cell
                    $colL = Get-ColLetter $c
                    $addr = "${colL}${r}"
                    if ($isErr) {
                        $errorCells += @{ sheet = [string]$fsh.Name; cell = $addr; text = $tStr; formula = $fStr }
                    }
                    $nonEmpty += @{
                        cell          = $addr
                        column        = $colL
                        col_index     = $c
                        formula       = $fStr
                        r1c1          = [string]$cell.FormulaR1C1
                        has_formula   = [bool]$cell.HasFormula
                        text          = $tStr
                        is_error      = $isErr
                        number_format = [string]$cell.NumberFormat
                    }
                }
            }
            $bandRows += @{
                row        = $r
                non_empty  = $nonEmpty
                row_height = $rh
            }
        }

        $sentinels = @{}
        if ($sentinelCells) {
            foreach ($sAddr in $sentinelCells) {
                $key = [string]$sAddr
                $sentinels[$key] = Get-CellSnapshot $fsh $key
            }
        }

        $focusMeta = @{
            sheet_name    = [string]$fsh.Name
            used_range    = [string]$ur.Address($false, $false)
            used_last_row = $usedLastRow
            used_last_col = $usedLastCol
            shapes_count  = [int]$fsh.Shapes.Count
            col_widths    = $colWidths
            row_heights   = $rowHeights
            band_rows     = $bandRows
            error_cells   = $errorCells
            sentinels     = $sentinels
        }
    }

    return @{
        file_format    = [int]$wb.FileFormat
        has_vb_project = [bool]$wb.HasVBProject
        vb_count       = $vbCount
        sheet_count    = [int]$wb.Sheets.Count
        worksheet_count = [int]$wb.Worksheets.Count
        names_count    = [int]$wb.Names.Count
        sheets         = $sheetsMeta
        names          = $namesMeta
        focus_sheet    = $focusMeta
    }
}

function Normalize-FxHeader($value) {
    if ($value -isnot [string]) { return '' }
    $text = ($value.Normalize([Text.NormalizationForm]::FormD) -replace '\p{Mn}','').ToLowerInvariant().Replace([char]0x0131, [char]'i')
    return ($text -replace '[^a-z0-9]','')
}

function Test-FxProductColumn($values, [int]$firstRow, [int]$lastRow, [int]$quantity, [int]$price, [int]$total) {
    $matched = 0
    for ($r = $firstRow; $r -le [Math]::Min($lastRow, $firstRow + 20); $r++) {
        $q,$p,$t = $values[$r,$quantity],$values[$r,$price],$values[$r,$total]
        if ($q -is [double] -and $p -is [double] -and $t -is [double] -and $q -ne 0 -and $p -ne 0) {
            if ([Math]::Abs($q * $p - $t) -gt 0.05) { return $false }
            $matched++
        }
    }
    return $matched -ge 3
}

function Get-FxSheetPlan($sheet) {
    $used = $sheet.UsedRange
    $rows = $used.Row + $used.Rows.Count - 1
    $cols = $used.Column + $used.Columns.Count - 1
    if ($rows * $cols -gt 500000) { throw "FX_LIMIT:$($sheet.Name)" }
    if ($rows -lt 2 -or $cols -lt 2) { return $null }
    $range = $sheet.Range($sheet.Cells.Item(1,1),$sheet.Cells.Item($rows,$cols))
    $values = $range.Value2
    $formulas = $range.Formula
    $headers = @{}
    $quantityColumns = @{}
    $currencyHeadings = @{}
    $ledgerHeader = $false
    for ($r = 1; $r -le [Math]::Min($rows - 1,15); $r++) {
        for ($c = 1; $c -le $cols; $c++) {
            $label = Normalize-FxHeader $values[$r,$c]
            if ($label -match '^(?:bfiyat|birimfiyati?|(?:dolum)?tutar|bedel)(?:tl|try)?$') { $headers[$c] = $r }
            if ($label -match '^(?:miktar(?:litre)?|dolumlitre|litre|kilometre|id|tarihsaat|tarih)$') { $quantityColumns[$c] = $true }
            if ($label -eq 'tl' -and $c+2 -le $cols -and
                (Normalize-FxHeader $values[($r+1),$c]) -eq 'borc' -and
                (Normalize-FxHeader $values[($r+1),($c+1)]) -eq 'alacak' -and
                (Normalize-FxHeader $values[($r+1),($c+2)]) -eq 'bakiye') {
                $ledgerHeader = $true
                $currencyHeadings["${r}:${c}"] = @($r,$c)
                for ($n = $c; $n -le $c+2; $n++) { $headers[$n] = $r+1 }
            }
        }
    }
    if ($headers.Count -eq 0 -and $cols -ge 6 -and $sheet.Name -match '^\d{1,2}-\d{2}$' -and
        (Test-FxProductColumn $values 2 $rows 4 5 6)) {
        # Headerless monthly sheets can be recognized by their repeated quantity × unit-price relationship.
        $headers[5] = 1
        $headers[6] = 1
    }
    if ($headers.ContainsKey(6) -and $headers.ContainsKey(7) -and $cols -ge 8 -and
        (Normalize-FxHeader $values[1,8]) -eq 'carpim' -and (Test-FxProductColumn $values 2 $rows 5 6 8)) { $headers[8] = 1 }

    if ($headers.Count -eq 0) {
        if (@($values | Where-Object { $_ -is [double] -and $_ -ne 0 }).Count) { throw "FX_NO_MONEY_HEADERS:$($sheet.Name)" }
        return $null
    }
    $cells = [Collections.Generic.List[object]]::new()
    foreach ($c in $headers.Keys) {
        for ($r = $headers[$c]+1; $r -le $rows; $r++) {
            $v = $values[$r,$c]
            if ($v -is [double]) {
                $f = $formulas[$r,$c]
                $cells.Add(@{row=$r; col=$c; value=$v; formula=$f})
            }
        }
    }
    $targetKeys = @{}
    foreach ($cell in $cells) { $targetKeys["$($cell.row):$($cell.col)"] = $true }
    # Invoice reconciliation blocks identify the amount through a same-column total
    # and an adjacent invoice label. The date/quantity columns stay outside the target.
    for ($c=3; $c -le $cols; $c++) {
        if ($headers.ContainsKey($c) -or $quantityColumns.ContainsKey($c)) { continue }
        $colLabel = Get-ColLetter $c
        $sumPattern = '^=SUM\(' + $colLabel + '(\d+):' + $colLabel + '(\d+)\)$'
        for ($r=2; $r -le $rows; $r++) {
            if ($formulas[$r,$c] -isnot [string] -or $formulas[$r,$c] -notmatch $sumPattern) { continue }
            $from,$to = [int]$Matches[1],[int]$Matches[2]
            if ($from -lt 1 -or $from -gt $to -or $to -ge $r) { continue }
            $invoice = $false
            for ($n=$from; $n -le $to; $n++) {
                if ((Normalize-FxHeader $values[$n,($c-1)]) -match 'efatura' -or
                    ((Normalize-FxHeader $values[$n,($c-2)]) -match 'efatura' -and $null -eq $values[$n,($c-1)])) {
                    $invoice = $true
                    break
                }
            }
            if (!$invoice) { continue }
            for ($n=$from; $n -le $to; $n++) {
                if ($values[$n,$c] -is [double] -and !$targetKeys.ContainsKey("${n}:${c}")) {
                    $cells.Add(@{row=$n;col=$c;value=($values[$n,$c]);formula=($formulas[$n,$c])})
                    $targetKeys["${n}:${c}"] = $true
                }
            }
        }
    }
    # A same-row difference of a known monetary value and an unlabelled constant
    # identifies the second amount in layouts that omit reconciliation headers.
    for ($c=1; $c -le $cols; $c++) {
        if ($headers.ContainsKey($c) -or $quantityColumns.ContainsKey($c)) { continue }
        for ($r=1; $r -le $rows; $r++) {
            if ($formulas[$r,$c] -isnot [string] -or $formulas[$r,$c] -notmatch '^=\+?([A-Z]{1,2})(\d+)-([A-Z]{1,2})(\d+)$') { continue }
            if ([int]$Matches[2] -ne $r -or [int]$Matches[4] -ne $r) { continue }
            $left = $Matches[1]; $right = $Matches[3]
            $leftCol = 0; $rightCol = 0
            foreach ($ch in $left.ToCharArray()) { $leftCol = 26*$leftCol + ([int]$ch-64) }
            foreach ($ch in $right.ToCharArray()) { $rightCol = 26*$rightCol + ([int]$ch-64) }
            if ($rightCol -le $cols -and $targetKeys.ContainsKey("${r}:${leftCol}") -and
                !$targetKeys.ContainsKey("${r}:${rightCol}") -and !$quantityColumns.ContainsKey($rightCol) -and
                $values[$r,$rightCol] -is [double] -and -not (
                    $formulas[$r,$rightCol] -is [string] -and $formulas[$r,$rightCol].StartsWith('=')
                )) {
                $cells.Add(@{row=$r;col=$rightCol;value=($values[$r,$rightCol]);formula=($formulas[$r,$rightCol])})
                $targetKeys["${r}:${rightCol}"] = $true
                if ($values[$r,$c] -is [double]) {
                    $cells.Add(@{row=$r;col=$c;value=($values[$r,$c]);formula=($formulas[$r,$c])})
                    $targetKeys["${r}:${c}"] = $true
                }
            }
        }
    }
    for ($r = 1; $r -le [Math]::Min($rows,8); $r++) {
        if ((Normalize-FxHeader $values[$r,2]) -match 'toplam(?:maliyet|tutar)' -and $cols -ge 7 -and $values[$r,7] -is [double]) {
            $cells.Add(@{row=$r; col=7; value=($values[$r,7]); formula=($formulas[$r,7])})
        }
    }
    # The ledger's auxiliary balance chain is linked directly to its TL debit/credit block.
    if ($ledgerHeader -and $rows -ge 26 -and $cols -ge 16 -and $formulas[24,16] -eq '=+O24-H24' -and
        $formulas[26,16] -match '^=\+P24-[0-9]+(?:\.[0-9]+)?$' -and $values[24,15] -is [double]) {
        $cells.Add(@{row=24; col=15; value=($values[24,15]); formula=($formulas[24,15])})
        $cells.Add(@{row=24; col=16; value=($values[24,16]); formula=($formulas[24,16])})
        $cells.Add(@{row=26; col=16; value=($values[26,16]); formula=($formulas[26,16]); scale_literal=$true})
    }
    return @{name=[string]$sheet.Name; rows=$rows; cols=$cols; values=$values; formulas=$formulas; cells=$cells;
             headers=$headers; quantityColumns=$quantityColumns; currencyHeadings=$currencyHeadings; adjustments=@{}}
}

function Set-FxSheetValues($sheet, $plan, [double]$rate) {
    $rateText = $rate.ToString('R',[Globalization.CultureInfo]::InvariantCulture)
    foreach ($group in ($plan.cells | Group-Object -Property { $_.col })) {
        $constants = @($group.Group | Where-Object { $_.formula -isnot [string] -or !$_.formula.StartsWith('=') } | Sort-Object { $_.row })
        for ($i=0; $i -lt $constants.Count;) {
            $start = $i
            while ($i+1 -lt $constants.Count -and $constants[$i+1].row -eq ($constants[$i].row+1)) { $i++ }
            $segment = $sheet.Range($sheet.Cells.Item($constants[$start].row,$constants[$start].col),$sheet.Cells.Item($constants[$i].row,$constants[$i].col))
            if ($i -eq $start) { $segment.Value2 = [double]($constants[$i].value/$rate) }
            else {
                $new = [object[,]]::new($i-$start+1,1)
                for ($n=$start; $n -le $i; $n++) { $new[($n-$start),0] = [double]($constants[$n].value/$rate) }
                $segment.Value2 = $new
            }
            $i++
        }
    }
    foreach ($cell in $plan.cells) {
        if ($cell.scale_literal) {
            $sheet.Cells.Item($cell.row,$cell.col).Formula = ($cell.formula -replace '-([0-9.]+)$', ('-($1/' + $rateText + ')'))
        } elseif ($cell.formula -is [string] -and $cell.formula -match '^=[+\-]?[0-9]+(?:\.[0-9]+)?(?:[+\-*/][0-9]+(?:\.[0-9]+)?)*$') {
            $sheet.Cells.Item($cell.row,$cell.col).Formula = '=(' + $cell.formula.Substring(1) + ')/' + $rateText
        }
    }
    foreach ($c in $plan.headers.Keys) {
        $r = $plan.headers[$c]
        $label = [string]$plan.values[$r,$c]
        if ($label) {
            $label = if ($label -match '(?i)\b(?:TL|TRY)\b') { $label -replace '(?i)\b(?:TL|TRY)\b','USD' } else { "$label (USD)" }
        } else { $label = if ($c -eq 5) { 'B.Fiyat (USD)' } else { 'Tutar (USD)' } }
        $sheet.Cells.Item($r,$c).Value2 = $label
    }
    foreach ($position in $plan.currencyHeadings.Values) { $sheet.Cells.Item($position[0],$position[1]).Value2 = 'USD' }
}

function Test-FxWorkbook($book, $plans, [double]$rate) {
    $errors = [Collections.Generic.List[string]]::new()
    foreach ($plan in $plans) {
        $sheet = $book.Worksheets.Item($plan.name)
        $range = $sheet.Range($sheet.Cells.Item(1,1),$sheet.Cells.Item($plan.rows,$plan.cols))
        $after = $range.Value2
        $formulas = $range.Formula
        $target = @{}
        foreach ($cell in $plan.cells) {
            $target["$($cell.row):$($cell.col)"] = $true
            $value = $after[$cell.row,$cell.col]
            $expected = $cell.value / $rate
            if ($value -isnot [double] -or [Math]::Abs($value-$expected) -gt [Math]::Max(0.00001,[Math]::Abs($expected)*0.000001)) {
                $errors.Add("$($sheet.Name)!$(Get-ColLetter $cell.col)$($cell.row)")
                if ($errors.Count -ge 12) { return $errors.ToArray() }
            }
        }
        for ($r=1; $r -le $plan.rows; $r++) {
            for ($c=1; $c -le $plan.cols; $c++) {
                if ($target.ContainsKey("${r}:${c}") -or $plan.headers[$c] -eq $r -or $plan.currencyHeadings.ContainsKey("${r}:${c}")) { continue }
                $priorFormula = $plan.formulas[$r,$c]
                $expectedFormula = if ($plan.adjustments.ContainsKey("${r}:${c}")) { $plan.adjustments["${r}:${c}"] } else { $priorFormula }
                if ($formulas[$r,$c] -ceq $expectedFormula -and !$plan.quantityColumns.ContainsKey($c) -and
                    $priorFormula -is [string] -and $priorFormula.StartsWith('=') -and
                    $plan.values[$r,$c] -is [double] -and $after[$r,$c] -is [double] -and
                    [Math]::Abs(($after[$r,$c]) - (($plan.values[$r,$c])/$rate)) -le 0.00001) { continue }
                if ($formulas[$r,$c] -cne $expectedFormula -or (
                    $plan.values[$r,$c] -is [double] -and ($after[$r,$c] -isnot [double] -or
                    [Math]::Abs(($after[$r,$c]) - ($plan.values[$r,$c])) -gt 0.00001))) {
                    $errors.Add("$($sheet.Name)!$(Get-ColLetter $c)$r")
                    if ($errors.Count -ge 12) { return $errors.ToArray() }
                }
            }
        }
    }
    return $errors.ToArray()
}

function Update-FxMonetaryLiterals($book, $plans, [double]$rate) {
    $culture = [Globalization.CultureInfo]::InvariantCulture
    $rateText = $rate.ToString('R',$culture)
    foreach ($plan in $plans) {
        $sheet = $book.Worksheets.Item($plan.name)
        $after = $sheet.Range($sheet.Cells.Item(1,1),$sheet.Cells.Item($plan.rows,$plan.cols)).Value2
        for ($r=1; $r -le $plan.rows; $r++) {
            for ($c=1; $c -le $plan.cols; $c++) {
                if ($plan.quantityColumns.ContainsKey($c)) { continue }
                $formula = $plan.formulas[$r,$c]
                $old = $plan.values[$r,$c]
                $current = $after[$r,$c]
                if ($formula -isnot [string] -or $old -isnot [double] -or $current -isnot [double] -or
                    [Math]::Abs($current-$old) -lt 0.00001) { continue }
                if ($formula -match '^=([0-9]+(?:\.[0-9]+)?)(\+\$?[A-Z]{1,3}\$?\d+)$') {
                    $literal = [double]::Parse($Matches[1],$culture)
                    if ([Math]::Abs(($current - $literal + $literal/$rate) - $old/$rate) -le 0.00001) {
                        $next = '=(' + $Matches[1] + '/' + $rateText + ')' + $Matches[2]
                        $sheet.Cells.Item($r,$c).Formula = $next
                        $plan.adjustments["${r}:${c}"] = $next
                    }
                }
            }
        }
    }
}

$req = Get-Content -Path $RequestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$action = [string]$req.action
$resp = @{ ok = $false; action = $action }

$excel = $null
$wb = $null
$wbVerify = $null

try {
    $excel = New-Object -ComObject Excel.Application
    Initialize-ExcelOptions $excel

    if ($action -eq 'probe') {
        $resp.ok = $true
        $resp.excel_version = [string]$excel.Version
    }
    elseif ($action -eq 'inspect') {
        $path = [string]$req.source_path
        $wb = $excel.Workbooks.Open($path, 0, $true)
        $focusSheet = [string]($req.focus_sheet)
        if (-not $focusSheet -and $wb.Worksheets.Count -gt 0) {
            $focusSheet = [string]$wb.Worksheets.Item(1).Name
        }
        $sStart = if ($req.scan_start_row) { [int]$req.scan_start_row } else { 1 }
        $sEnd = if ($req.scan_end_row) { [int]$req.scan_end_row } else { 40 }
        $mCols = if ($req.max_cols) { [int]$req.max_cols } else { 24 }
        $sentinels = @()
        if ($req.sentinel_cells) { $sentinels = @($req.sentinel_cells) }
        $resp.snapshot = Get-WorkbookSnapshot $wb $focusSheet $sStart $sEnd $mCols $sentinels
        $resp.ok = $true
        $wb.Close($false)
        $wb = $null
    }
    elseif ($action -eq 'verify') {
        $path = [string]$req.target_path
        $wb = $excel.Workbooks.Open($path, 0, $true)
        $focusSheet = [string]($req.focus_sheet)
        if (-not $focusSheet -and $wb.Worksheets.Count -gt 0) {
            $focusSheet = [string]$wb.Worksheets.Item(1).Name
        }
        $sStart = if ($req.scan_start_row) { [int]$req.scan_start_row } else { 1 }
        $sEnd = if ($req.scan_end_row) { [int]$req.scan_end_row } else { 40 }
        $mCols = if ($req.max_cols) { [int]$req.max_cols } else { 24 }
        $sentinels = @()
        if ($req.sentinel_cells) { $sentinels = @($req.sentinel_cells) }
        $resp.snapshot = Get-WorkbookSnapshot $wb $focusSheet $sStart $sEnd $mCols $sentinels
        $resp.ok = $true
        $wb.Close($false)
        $wb = $null
    }
    elseif ($action -eq 'convert_currency') {
        $rate = [double]$req.rate
        if ($rate -le 0 -or [double]::IsNaN($rate) -or [double]::IsInfinity($rate)) { throw 'FX_INVALID_RATE' }
        $workPath = [string]$req.work_path
        $wb = $excel.Workbooks.Open($workPath,0,$false)
        $before = Get-WorkbookSnapshot $wb '' 1 1 1 @()
        $plans = @()
        $excel.CalculateFull()
        foreach ($sheet in $wb.Worksheets) {
            if ($req.scope -eq 'report' -and $sheet.Name -ne 'Rapor') { continue }
            $plan = Get-FxSheetPlan $sheet
            if ($plan) { $plans += $plan }
        }
        if (!$plans.Count) { throw 'FX_NO_MONEY_HEADERS' }
        foreach ($plan in $plans) { Set-FxSheetValues $wb.Worksheets.Item($plan.name) $plan $rate }
        $excel.CalculateFull()
        Update-FxMonetaryLiterals $wb $plans $rate
        $excel.CalculateFull()
        $mismatches = @(Test-FxWorkbook $wb $plans $rate)
        if ($mismatches.Count) { throw "FX_VERIFICATION:hesaplama: $($mismatches -join ', ')" }
        $wb.Save()
        $wb.Close($false)
        $wb = $null
        $wbVerify = $excel.Workbooks.Open($workPath,0,$true)
        $after = Get-WorkbookSnapshot $wbVerify '' 1 1 1 @()
        foreach ($key in @('file_format','has_vb_project','sheet_count','names_count','sheets')) {
            if ((ConvertTo-Json -InputObject $before[$key] -Depth 8 -Compress) -cne (ConvertTo-Json -InputObject $after[$key] -Depth 8 -Compress)) { throw "FX_STRUCTURE:$key" }
        }
        $mismatches = @(Test-FxWorkbook $wbVerify $plans $rate)
        if ($mismatches.Count) { throw "FX_VERIFICATION:kayit sonrasi: $($mismatches -join ', ')" }
        $resp.ok = $true
        $resp.converted_cells = ($plans | ForEach-Object { $_.cells.Count } | Measure-Object -Sum).Sum
        $resp.converted_sheets = @($plans | ForEach-Object { $_.name })
    }
    elseif ($action -eq 'edit_and_verify') {
        $workPath = [string]$req.work_path
        $focusSheet = [string]$req.focus_sheet
        $sStart = if ($req.scan_start_row) { [int]$req.scan_start_row } else { 1 }
        $sEnd = if ($req.scan_end_row) { [int]$req.scan_end_row } else { 40 }
        $mCols = if ($req.max_cols) { [int]$req.max_cols } else { 24 }
        $sentinels = @()
        if ($req.sentinel_cells) { $sentinels = @($req.sentinel_cells) }

        # 1) Open working copy only (UpdateLinks = 0, AutomationSecurity = 3)
        $wb = $excel.Workbooks.Open($workPath, 0, $false)
        $beforeSnap = Get-WorkbookSnapshot $wb $focusSheet $sStart $sEnd $mCols $sentinels

        $appliedChanges = @()
        $touchedSheets = New-Object 'System.Collections.Generic.HashSet[string]'
        $formatBeforeByCell = @{}

        foreach ($op in @($req.operations)) {
            $shName = [string]$op.sheet_name
            $sh = Resolve-Worksheet $wb $shName
            [void]$touchedSheets.Add([string]$sh.Name)
            $opKind = [string]$op.operation
            $allowOverwrite = [bool]$op.allow_overwrite

            $srcFormulaR1C1 = $null
            $srcHasFormula = $false
            $srcCellAddr = [string]$op.source_cell
            if ($opKind -eq 'extend_formulas') {
                if (-not $srcCellAddr) { throw 'MISSING_SOURCE_CELL' }
                $srcCell = $sh.Range($srcCellAddr)
                $srcHasFormula = [bool]$srcCell.HasFormula
                if (-not $srcHasFormula) {
                    throw "SOURCE_CELL_NOT_FORMULA:${shName}!${srcCellAddr}"
                }
                $srcFormulaR1C1 = [string]$srcCell.FormulaR1C1
            }

            foreach ($tAddr in @($op.target_cells)) {
                $addr = [string]$tAddr
                $dst = $sh.Range($addr)
                $existingFormula = [string]$dst.Formula
                $existingText = [string]$dst.Text
                if (-not $allowOverwrite -and ($existingFormula -ne '' -or $existingText.Trim() -ne '')) {
                    throw "NON_EMPTY_TARGET_CELL:${shName}!${addr}"
                }
                $key = "${shName}!${addr}"
                $formatBeforeByCell[$key] = Get-FormattingSignature $dst

                $beforeFormula = $existingFormula
                $beforeText = $existingText
                if ($opKind -eq 'extend_formulas') {
                    $dst.FormulaR1C1 = $srcFormulaR1C1
                }
                elseif ($opKind -eq 'set_formula') {
                    $dst.Formula = [string]$op.formula
                }
                elseif ($opKind -eq 'set_value') {
                    $dst.Value2 = $op.value
                }
                else {
                    throw "UNSUPPORTED_OPERATION:$opKind"
                }

                $appliedChanges += @{
                    sheet         = [string]$sh.Name
                    cell          = [string]$dst.Address($false, $false)
                    operation     = $opKind
                    source_cell   = $srcCellAddr
                    before_formula = $beforeFormula
                    before_text   = $beforeText
                    expected_after_formula = [string]$dst.Formula
                }
            }
        }

        # Recalculate workbook without touching macros or external links
        $excel.Calculate()

        # Save in native format in place (never SaveAs to .xlsx)
        $wb.Save()
        $wb.Close($false)
        $wb = $null

        # 2) Independent re-open of saved file to verify clean open, formulas, formatting & structural parity
        $wbVerify = $excel.Workbooks.Open($workPath, 0, $true)
        $afterSnap = Get-WorkbookSnapshot $wbVerify $focusSheet $sStart $sEnd $mCols $sentinels

        $verifiedCells = @()
        $formatDiffs = @()
        $newFormulaErrors = @()

        foreach ($chg in $appliedChanges) {
            $vsh = Resolve-Worksheet $wbVerify ([string]$chg.sheet)
            $snap = Get-CellSnapshot $vsh ([string]$chg.cell)
            $key = "$($chg.sheet)!$($chg.cell)"
            $afterFmt = Get-FormattingSignature ($vsh.Range([string]$chg.cell))
            $beforeFmt = $formatBeforeByCell[$key]
            if ($beforeFmt) {
                foreach ($fk in @('number_format', 'merge_cells', 'font_name', 'font_size', 'font_bold', 'interior_color')) {
                    if ($beforeFmt.ContainsKey($fk) -and $afterFmt.ContainsKey($fk) -and ([string]$beforeFmt[$fk] -ne [string]$afterFmt[$fk])) {
                        $formatDiffs += "${key}.${fk}:$($beforeFmt[$fk])->$($afterFmt[$fk])"
                    }
                }
            }
            if ($snap.is_error) {
                $newFormulaErrors += @{ sheet = $chg.sheet; cell = $chg.cell; text = $snap.text; formula = $snap.formula }
            }
            $verifiedCells += @{
                sheet          = $chg.sheet
                cell           = $snap.address
                operation      = $chg.operation
                source_cell    = $chg.source_cell
                before_formula = $chg.before_formula
                after_formula  = $snap.formula
                after_r1c1     = $snap.r1c1
                after_text     = $snap.text
                after_value    = $snap.value_str
                number_format  = $snap.number_format
                is_error       = $snap.is_error
            }
        }

        $wbVerify.Close($false)
        $wbVerify = $null

        $resp.ok = $true
        $resp.before_snapshot = $beforeSnap
        $resp.after_snapshot = $afterSnap
        $resp.applied_changes = $verifiedCells
        $resp.format_diffs = $formatDiffs
        $resp.cell_formula_errors = $newFormulaErrors
    }
    else {
        throw "UNKNOWN_ACTION:$action"
    }
}
catch {
    $resp.ok = $false
    $resp.error = $_.Exception.Message
}
finally {
    if ($wbVerify -ne $null) {
        try { $wbVerify.Close($false) } catch {}
        try { [void][System.Runtime.Interopservices.Marshal]::FinalReleaseComObject($wbVerify) } catch {}
    }
    if ($wb -ne $null) {
        try { $wb.Close($false) } catch {}
        try { [void][System.Runtime.Interopservices.Marshal]::FinalReleaseComObject($wb) } catch {}
    }
    if ($excel -ne $null) {
        try { $excel.Quit() } catch {}
        try { [void][System.Runtime.Interopservices.Marshal]::FinalReleaseComObject($excel) } catch {}
    }
    [GC]::Collect()
    [GC]::WaitForPendingFinalizers()
}

$jsonOut = $resp | ConvertTo-Json -Depth 12 -Compress
[System.IO.File]::WriteAllText($ResponsePath, $jsonOut, (New-Object System.Text.UTF8Encoding($false)))
