# Cria o atalho "Decup" na Área de Trabalho e no Menu Iniciar (salvo em UTF-8 com BOM para o PowerShell 5.1).
# Uso:  powershell -ExecutionPolicy Bypass -File criar_atalho.ps1 [-SemMenuIniciar]
# O atalho abre o lançador (decup.pyw) com o pythonw.exe da venv, sem janela de console.
param([switch]$SemMenuIniciar)

$ErrorActionPreference = 'Stop'
$App      = Split-Path -Parent $MyInvocation.MyCommand.Path
$Pythonw  = Join-Path $App '.venv\Scripts\pythonw.exe'
$Lancador = Join-Path $App 'decup.pyw'
$Icone    = Join-Path $App 'assets\Decup.ico'
$Descricao = 'Decup — seleção de fotos'

foreach ($f in @($Pythonw, $Lancador, $Icone)) {
    if (-not (Test-Path -LiteralPath $f)) { throw "Arquivo não encontrado: $f" }
}

$destinos = @([Environment]::GetFolderPath('Desktop'))   # pode estar no OneDrive ("Área de Trabalho")
if (-not $SemMenuIniciar) { $destinos += [Environment]::GetFolderPath('Programs') }

$shell = New-Object -ComObject WScript.Shell
$erros = 0
foreach ($pasta in $destinos) {
    if (-not (Test-Path -LiteralPath $pasta)) { Write-Warning "Pasta não existe: $pasta"; $erros++; continue }
    $lnk = Join-Path $pasta 'Decup.lnk'
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath       = $Pythonw
    $s.Arguments        = '"' + $Lancador + '"'
    $s.WorkingDirectory = $App
    $s.IconLocation     = "$Icone,0"
    $s.Description      = $Descricao
    $s.WindowStyle      = 1
    $s.Save()

    # conferência: relê o atalho gravado
    $r = $shell.CreateShortcut($lnk)
    $ok = ($r.TargetPath -eq $Pythonw) -and ($r.Arguments -eq ('"' + $Lancador + '"')) -and
          ($r.WorkingDirectory -eq $App) -and ($r.IconLocation -eq "$Icone,0") -and ($r.Description -eq $Descricao)
    if ($ok) { Write-Host "OK  $lnk" } else { Write-Warning "Atalho diferente do esperado: $lnk"; $erros++ }
    Write-Host "    destino:  $($r.TargetPath) $($r.Arguments)"
    Write-Host "    iniciar:  $($r.WorkingDirectory)"
    Write-Host "    ícone:    $($r.IconLocation)"
    Write-Host "    descrição: $($r.Description)"
}
if ($erros) { exit 1 }
