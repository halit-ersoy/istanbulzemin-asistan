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
