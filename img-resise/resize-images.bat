<# :
@echo off
rem ===================================================================
rem  Image Downsizer - double-click me inside a folder of pictures.
rem  Nothing to install: it only uses what Windows 10/11 already has.
rem ===================================================================
setlocal DisableDelayedExpansion
title Image Downsizer
set "IMGRESIZE_SELF=%~f0"
set "PSModulePath="
set "PS_EXE=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if exist "%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe" set "PS_EXE=%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
"%PS_EXE%" -NoProfile -ExecutionPolicy Bypass -Command "if ($ExecutionContext.SessionState.LanguageMode -ne 'FullLanguage') { Write-Host 'PowerShell is locked down on this PC. Please ask your IT department for help.'; exit 1 }; & ([ScriptBlock]::Create([IO.File]::ReadAllText($env:IMGRESIZE_SELF)))"
set "RC=%errorlevel%"
echo.
echo Press any key to close this window...
pause >nul
exit /b %RC%
#>

# Everything below is PowerShell. It runs on the Windows PowerShell and
# imaging codecs that ship with Windows, so nothing is downloaded.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

# ------------------------------ Settings ------------------------------
$MinSide      = 7680   # "8K": a picture is halved when its width OR height is at least this
$JpegQuality  = 95     # quality of re-saved JPEG pictures (1-100)
$BackupName   = '.originals'
$LogName      = 'resize-log.csv'
$TempPrefix   = '~img-resize-'
$Extensions   = '.jpg', '.jpeg', '.jfif', '.jpe', '.png'
$OtherTypes   = '.gif', '.bmp', '.tif', '.tiff', '.webp', '.heic', '.heif', '.avif'
# ----------------------------------------------------------------------

# Small C# helpers (compiled on the fly by the .NET that ships with Windows).
$Engine = @'
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

public static class ImgTools
{
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool MoveFileEx(string from, string to, int flags);

    // Renames "from" over "to" in one step, so "to" is never left half-written.
    public static void MoveOver(string from, string to)
    {
        if (!MoveFileEx(from, to, 0x1 | 0x8)) throw new Win32Exception(); // replace existing, write through
    }

    // "JPEG", "PNG" or null, decided by the file's content and never by its name.
    public static string DetectFormat(string path)
    {
        byte[] h = new byte[8];
        int read;
        using (FileStream s = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
            read = s.Read(h, 0, 8);
        if (read >= 3 && h[0] == 0xFF && h[1] == 0xD8 && h[2] == 0xFF) return "JPEG";
        if (read == 8 && h[0] == 0x89 && h[1] == 'P' && h[2] == 'N' && h[3] == 'G') return "PNG";
        return null;
    }

    // Halves a band of rows with a 2x2 average, keeping the pixel format.
    // depth = bytes per channel (1 or 2); alpha = index of the alpha channel or -1.
    // With odd sizes the last row/column is simply reused.
    public static void Halve(byte[] src, int width, int rows, byte[] dst, int firstRow,
                             int channels, int depth, int alpha)
    {
        int pixel = channels * depth;
        int newWidth = (width + 1) / 2;
        int[] at = new int[4];
        for (int y = 0; y < (rows + 1) / 2; y++)
        {
            int top = 2 * y * width * pixel;
            int bottom = Math.Min(2 * y + 1, rows - 1) * width * pixel;
            for (int x = 0; x < newWidth; x++)
            {
                int left = 2 * x * pixel;
                int right = Math.Min(2 * x + 1, width - 1) * pixel;
                at[0] = top + left; at[1] = top + right; at[2] = bottom + left; at[3] = bottom + right;
                int target = ((firstRow + y) * newWidth + x) * pixel;
                long opacity = 0;
                if (alpha >= 0)
                    for (int i = 0; i < 4; i++) opacity += Sample(src, at[i] + alpha * depth, depth);
                for (int c = 0; c < channels; c++)
                {
                    long sum = 0, value;
                    if (alpha >= 0 && c != alpha && opacity > 0)
                    {
                        // Weight colours by opacity so see-through pixels don't bleed into edges.
                        for (int i = 0; i < 4; i++)
                            sum += Sample(src, at[i] + c * depth, depth) * Sample(src, at[i] + alpha * depth, depth);
                        value = (sum + opacity / 2) / opacity;
                    }
                    else
                    {
                        for (int i = 0; i < 4; i++) sum += Sample(src, at[i] + c * depth, depth);
                        value = (sum + 2) / 4;
                    }
                    dst[target + c * depth] = (byte)value;
                    if (depth == 2) dst[target + c * depth + 1] = (byte)(value >> 8);
                }
            }
        }
    }

    static long Sample(byte[] b, int i, int depth)
    {
        return depth == 1 ? b[i] : b[i] | (b[i + 1] << 8);
    }

    // The Windows encoder drops camera data (EXIF), colour profile etc. Copy those
    // blocks from the original, byte for byte, into the new JPEG.
    public static byte[] CopyJpegMetadata(byte[] original, byte[] encoded, int width, int height)
    {
        int originalEnd, encodedEnd;
        MemoryStream result = new MemoryStream();
        result.Write(encoded, 0, 2);
        foreach (byte[] seg in JpegSegments(original, out originalEnd))
        {
            byte m = seg[1];
            bool isExif = m == 0xE1 && Has(seg, 4, "Exif\0\0");
            bool keep = m == 0xE0 || m == 0xE1 || m == 0xED || m == 0xFE || (m == 0xE2 && Has(seg, 4, "ICC_PROFILE\0"));
            if (!keep) continue;
            if (isExif) PatchExifSize(seg, width, height);
            result.Write(seg, 0, seg.Length);
        }
        foreach (byte[] seg in JpegSegments(encoded, out encodedEnd))
        {
            byte m = seg[1];
            if (m == 0xE0 || m == 0xE1 || m == 0xE2 || m == 0xED || m == 0xFE) continue;
            result.Write(seg, 0, seg.Length);
        }
        result.Write(encoded, encodedEnd, encoded.Length - encodedEnd);
        return result.ToArray();
    }

    // Marker segments between the start of a JPEG and its image data.
    static List<byte[]> JpegSegments(byte[] data, out int end)
    {
        List<byte[]> segments = new List<byte[]>();
        int pos = 2;
        while (pos + 4 <= data.Length && data[pos] == 0xFF && data[pos + 1] != 0xDA)
        {
            byte marker = data[pos + 1];
            if (marker == 0xFF) { pos++; continue; }
            if (marker == 0x01 || (marker >= 0xD0 && marker <= 0xD8)) { pos += 2; continue; }
            int length = (data[pos + 2] << 8) | data[pos + 3];
            if (length < 2 || pos + 2 + length > data.Length) break;
            byte[] seg = new byte[2 + length];
            Buffer.BlockCopy(data, pos, seg, 0, seg.Length);
            segments.Add(seg);
            pos += seg.Length;
        }
        end = pos;
        return segments;
    }

    static bool Has(byte[] data, int at, string text)
    {
        if (at + text.Length > data.Length) return false;
        for (int i = 0; i < text.Length; i++)
            if (data[at + i] != (byte)text[i]) return false;
        return true;
    }

    // EXIF records the picture size; keep it truthful.
    static void PatchExifSize(byte[] seg, int width, int height)
    {
        const int tiff = 10;
        if (seg.Length < tiff + 8) return;
        bool little = seg[tiff] == 'I';
        PatchDirectory(seg, tiff, ReadNumber(seg, tiff + 4, 4, little), little, width, height, true);
    }

    static void PatchDirectory(byte[] seg, int tiff, long offset, bool little, int width, int height, bool followExif)
    {
        long start = tiff + offset;
        if (offset < 8 || start + 2 > seg.Length) return;
        long count = ReadNumber(seg, (int)start, 2, little);
        for (int i = 0; i < count; i++)
        {
            int entry = (int)start + 2 + i * 12;
            if (entry + 12 > seg.Length) return;
            long tag = ReadNumber(seg, entry, 2, little);
            long type = ReadNumber(seg, entry + 2, 2, little);
            int value = tag == 0x0100 || tag == 0xA002 ? width : (tag == 0x0101 || tag == 0xA003 ? height : 0);
            if (value > 0 && type == 3) WriteNumber(seg, entry + 8, 2, little, value);
            else if (value > 0 && type == 4) WriteNumber(seg, entry + 8, 4, little, value);
            else if (followExif && tag == 0x8769)
                PatchDirectory(seg, tiff, ReadNumber(seg, entry + 8, 4, little), little, width, height, false);
        }
    }

    static long ReadNumber(byte[] b, int pos, int size, bool little)
    {
        long v = 0;
        for (int i = 0; i < size; i++) v |= (long)b[pos + (little ? i : size - 1 - i)] << (8 * i);
        return v;
    }

    static void WriteNumber(byte[] b, int pos, int size, bool little, long v)
    {
        for (int i = 0; i < size; i++) b[pos + (little ? i : size - 1 - i)] = (byte)(v >> (8 * i));
    }

    // Same idea for PNG: keep the original colour profile, DPI, EXIF and text chunks.
    public static byte[] CopyPngMetadata(byte[] original, byte[] encoded)
    {
        // (the second group is HDR colour information, in old and new spellings)
        const string metadata = " cHRM gAMA sRGB iCCP pHYs eXIf tEXt zTXt iTXt tIME " +
                                " cICP mDCV mDCv cLLI cLLi ";
        List<byte[]> source = PngChunks(original), output = PngChunks(encoded);
        bool sameColourKind = IsGray(source[0]) == IsGray(output[0]);
        MemoryStream result = new MemoryStream();
        result.Write(encoded, 0, 8);
        result.Write(output[0], 0, output[0].Length);
        foreach (byte[] chunk in source)
        {
            string type = ChunkType(chunk);
            if (!metadata.Contains(" " + type + " ")) continue;
            if (type == "iCCP" && !sameColourKind) continue; // a grey profile is invalid on colour and vice versa
            result.Write(chunk, 0, chunk.Length);
        }
        for (int i = 1; i < output.Count; i++)
            if (!metadata.Contains(" " + ChunkType(output[i]) + " ")) result.Write(output[i], 0, output[i].Length);
        return result.ToArray();
    }

    // Why a picture must be left alone, or null if it is fine to resize.
    public static string FindProblem(byte[] data, string format)
    {
        const string damaged = "the file is cut off or damaged";
        if (format == "PNG")
        {
            List<byte[]> chunks = PngChunks(data);
            foreach (byte[] chunk in chunks)
            {
                string type = ChunkType(chunk);
                if (type == "acTL") return "animated PNG (resizing would lose the animation)";
                // Windows ignores checksums and would silently resize a damaged picture.
                if (" IHDR PLTE tRNS IDAT ".Contains(" " + type + " ") && !ChecksumOk(chunk)) return damaged;
            }
            return chunks.Count > 0 && ChunkType(chunks[chunks.Count - 1]) == "IEND" ? null : damaged;
        }
        // Windows would silently fill the missing part of a cut-off JPEG with grey.
        // Inside picture data FF D9 can only mean "end of picture".
        int pos;
        JpegSegments(data, out pos);
        for (; pos + 1 < data.Length; pos++)
            if (data[pos] == 0xFF && data[pos + 1] == 0xD9) return null;
        return damaged;
    }

    static List<byte[]> PngChunks(byte[] data)
    {
        List<byte[]> chunks = new List<byte[]>();
        long pos = 8;
        while (pos + 12 <= data.Length)
        {
            long length = ReadNumber(data, (int)pos, 4, false);
            if (pos + 12 + length > data.Length) break;
            byte[] chunk = new byte[12 + length];
            Buffer.BlockCopy(data, (int)pos, chunk, 0, chunk.Length);
            chunks.Add(chunk);
            pos += chunk.Length;
            if (ChunkType(chunk) == "IEND") break;
        }
        return chunks;
    }

    static string ChunkType(byte[] chunk) { return Encoding.ASCII.GetString(chunk, 4, 4); }

    static readonly uint[] CrcTable = BuildCrcTable();

    static uint[] BuildCrcTable()
    {
        uint[] table = new uint[256];
        for (uint n = 0; n < 256; n++)
        {
            uint c = n;
            for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1)));
            table[n] = c;
        }
        return table;
    }

    // Every PNG block ends with a CRC-32 of its type and data.
    static bool ChecksumOk(byte[] chunk)
    {
        uint c = 0xFFFFFFFFu;
        for (int i = 4; i < chunk.Length - 4; i++) c = CrcTable[(c ^ chunk[i]) & 0xFF] ^ (c >> 8);
        return (c ^ 0xFFFFFFFFu) == (uint)ReadNumber(chunk, chunk.Length - 4, 4, false);
    }

    static bool IsGray(byte[] header) { return header[17] == 0 || header[17] == 4; }
}
'@

# ------------------------------ Output --------------------------------
function Say([string]$Text = '', [string]$Color = 'Gray') { Write-Host $Text -ForegroundColor $Color }
function Say-Step([int]$Number, [string]$Text) { Say; Say "Step $Number of 4: $Text" 'Cyan' }
function Say-Start([string]$Text) { Write-Host ('      ' + "$Text ".PadRight(44, '.') + ' ') -NoNewline }
function Say-Done([string]$Text, [string]$Color = 'Green') { Write-Host $Text -ForegroundColor $Color }
function Format-Size([long]$Bytes) { if ($Bytes -lt 1MB) { '{0:N0} KB' -f [Math]::Ceiling($Bytes / 1KB) } else { '{0:N1} MB' -f ($Bytes / 1MB) } }

# ------------------------------ Helpers -------------------------------
# Compiles the C# above. The compiler inside Windows cannot write to a path with
# letters such as Cyrillic or (on many PCs) c-with-caron, which a user name can
# put into the TEMP path. In that case it gets a temporary folder with a plain name.
function Add-Engine {
    $work = $null
    $oldTemp = $env:TEMP
    $oldTmp = $env:TMP
    if ([IO.Path]::GetTempPath() -match '[^\x20-\x7E]') {
        # Only this account may write there, so nobody else can swap the compiled file.
        $private = New-Object Security.AccessControl.DirectorySecurity
        $private.SetAccessRuleProtection($true, $false)
        $private.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
            [Security.Principal.WindowsIdentity]::GetCurrent().User, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow')))
        foreach ($parent in $env:ProgramData, $env:PUBLIC) {
            try {
                $work = [IO.Directory]::CreateDirectory([IO.Path]::Combine($parent, $TempPrefix + [Guid]::NewGuid().ToString('N')), $private).FullName
                $env:TEMP = $env:TMP = $work
                break
            } catch { }
        }
    }
    try { Add-Type -TypeDefinition $Engine }
    finally {
        $env:TEMP = $oldTemp
        $env:TMP = $oldTmp
        if ($work) { try { [IO.Directory]::Delete($work, $true) } catch { } }
    }
}

$Sha = [Security.Cryptography.SHA256]::Create()
function Get-BytesHash([byte[]]$Bytes) { [BitConverter]::ToString($Sha.ComputeHash($Bytes)) }
function Get-PathHash([string]$Path) {
    $stream = [IO.File]::Open($Path, 'Open', 'Read', 'ReadWrite')
    try { [BitConverter]::ToString($Sha.ComputeHash($stream)) } finally { $stream.Dispose() }
}

function Read-ImageInfo([string]$Path) {
    $format = [ImgTools]::DetectFormat($Path)
    if (-not $format) { return $null }
    $stream = [IO.File]::Open($Path, 'Open', 'Read', 'Read')
    try {
        $decoder = [Windows.Media.Imaging.BitmapDecoder]::Create($stream, 'DelayCreation, PreservePixelFormat, IgnoreColorProfile', 'None')
        $frame = $decoder.Frames[0]
        New-Object PSObject -Property @{ Format = $format; Width = $frame.PixelWidth; Height = $frame.PixelHeight }
    } finally { $stream.Dispose() }
}

# Opens a picture held in memory. Camera data is only read on demand: loading
# it all up front makes Windows reject photos with slightly odd metadata.
function Open-Frame([byte[]]$Bytes) {
    $decoder = [Windows.Media.Imaging.BitmapDecoder]::Create((New-Object IO.MemoryStream(, $Bytes)), 'DelayCreation, PreservePixelFormat, IgnoreColorProfile', 'None')
    $decoder.Frames[0]
}

# Returns the bytes of a half-size copy of the picture, in the same file format.
function Get-HalvedImage([byte[]]$Original, [string]$Format) {
    $source = Open-Frame $Original
    $dpiX = $source.DpiX
    $dpiY = $source.DpiY

    # channels, bytes per channel, alpha channel (-1 = none)
    $layouts = @{ Gray8 = 1, 1, -1; Gray16 = 1, 2, -1; Bgr24 = 3, 1, -1; Bgra32 = 4, 1, 3
                  Rgb48 = 3, 2, -1; Rgba64 = 4, 2, 3; Cmyk32 = 4, 1, -1 }
    $name = $source.Format.ToString()
    if (-not $layouts.ContainsKey($name)) {
        # palette and 1/2/4-bit pictures are expanded first
        $opaquePalette = $name -like 'Indexed*' -and -not ($source.Palette.Colors | Where-Object { $_.A -lt 255 })
        $name = if ($name -match '^(BlackWhite|Gray2|Gray4)$') { 'Gray8' }
                elseif ($opaquePalette -or $name -match '^(Bgr|Rgb)(32|24|555|565|101010)$') { 'Bgr24' }
                else { 'Bgra32' }
        $source = New-Object Windows.Media.Imaging.FormatConvertedBitmap($source, [Windows.Media.PixelFormats]::$name, $null, 0)
    }
    $channels, $depth, $alpha = $layouts[$name]

    $width = $source.PixelWidth
    $height = $source.PixelHeight
    $newWidth = [int][Math]::Ceiling($width / 2.0)
    $newHeight = [int][Math]::Ceiling($height / 2.0)
    $stride = $width * $channels * $depth
    $newStride = $newWidth * $channels * $depth
    $pixels = New-Object byte[] ($newStride * $newHeight)
    $bandRows = 256
    $band = New-Object byte[] ($stride * $bandRows)
    for ($y = 0; $y -lt $height; $y += $bandRows) {
        $rows = [Math]::Min($bandRows, $height - $y)
        $source.CopyPixels((New-Object Windows.Int32Rect(0, $y, $width, $rows)), $band, $stride, 0)
        [ImgTools]::Halve($band, $width, $rows, $pixels, $y / 2, $channels, $depth, $alpha)
    }

    $bitmap = [Windows.Media.Imaging.BitmapSource]::Create($newWidth, $newHeight, $dpiX, $dpiY, [Windows.Media.PixelFormats]::$name, $null, $pixels, $newStride)
    if ($Format -eq 'JPEG') {
        $encoder = New-Object Windows.Media.Imaging.JpegBitmapEncoder
        $encoder.QualityLevel = $JpegQuality
    } else {
        $encoder = New-Object Windows.Media.Imaging.PngBitmapEncoder
    }
    $encoder.Frames.Add([Windows.Media.Imaging.BitmapFrame]::Create($bitmap))
    $output = New-Object IO.MemoryStream
    $encoder.Save($output)

    if ($Format -eq 'JPEG') { $result = [ImgTools]::CopyJpegMetadata($Original, $output.ToArray(), $newWidth, $newHeight) }
    else { $result = [ImgTools]::CopyPngMetadata($Original, $output.ToArray()) }
    , $result
}

function New-TempPath([string]$Folder) { [IO.Path]::Combine($Folder, $TempPrefix + [Guid]::NewGuid().ToString('N') + '.tmp') }

# Temp files only ever hold copies, so leftovers of an interrupted run can go.
function Remove-Leftovers([string]$Folder) {
    if (-not [IO.Directory]::Exists($Folder)) { return }
    foreach ($path in [IO.Directory]::GetFiles($Folder)) {
        if ([IO.Path]::GetFileName($path) -notlike "$TempPrefix*.tmp") { continue }
        try {
            [IO.File]::SetAttributes($path, 'Normal')
            [IO.File]::Delete($path)
            Say '      Removed a leftover temporary file from an interrupted run.'
        } catch { }
    }
}

# Copies the picture into the backup folder and proves the copy is identical.
# An existing backup is NEVER overwritten: a different file gets "name (2).ext".
# The copy gets its real name only when complete, so closing the window half-way
# can never leave a cut-off file that looks like an original.
function Backup-Original([string]$Path, [string]$Hash, [string]$BackupDir) {
    $base = [IO.Path]::GetFileNameWithoutExtension($Path)
    $extension = [IO.Path]::GetExtension($Path)
    for ($i = 1; $i -lt 1000; $i++) {
        $name = if ($i -eq 1) { "$base$extension" } else { "$base ($i)$extension" }
        $target = [IO.Path]::Combine($BackupDir, $name)
        if ([IO.Directory]::Exists($target)) { continue }
        if ([IO.File]::Exists($target)) {
            if ((Get-PathHash $target) -eq $Hash) { return $target }  # saved by an earlier run
            continue
        }
        $temp = New-TempPath $BackupDir
        try {
            [IO.File]::Copy($Path, $temp)
            if ((Get-PathHash $temp) -ne $Hash) { throw 'the backup copy does not match the original (was the file being changed?)' }
            # Force the backup onto the disk before the original is touched.
            $attributes = [IO.File]::GetAttributes($temp)
            [IO.File]::SetAttributes($temp, 'Normal')
            $stream = New-Object IO.FileStream($temp, [IO.FileMode]::Open, [IO.FileAccess]::Write)
            try { $stream.Flush($true) } finally { $stream.Dispose() }
            [IO.File]::SetAttributes($temp, $attributes)
            [IO.File]::Move($temp, $target)   # fails instead of replacing anything
        } finally {
            if ([IO.File]::Exists($temp)) { try { [IO.File]::SetAttributes($temp, 'Normal'); [IO.File]::Delete($temp) } catch { } }
        }
        return $target
    }
    throw 'too many backups with the same name'
}

# Writes the new picture next to the original and checks that it opens correctly.
function New-CheckedTempFile([string]$Folder, [byte[]]$Content, [int]$Width, [int]$Height) {
    $temp = New-TempPath $Folder
    try {
        $stream = New-Object IO.FileStream($temp, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
        try { $stream.Write($Content, 0, $Content.Length); $stream.Flush($true) } finally { $stream.Dispose() }
        $written = [IO.File]::ReadAllBytes($temp)
        if ((Get-BytesHash $written) -ne (Get-BytesHash $Content)) { throw 'the new file was not written correctly' }
        $frame = Open-Frame $written
        if ($frame.PixelWidth -ne $Width -or $frame.PixelHeight -ne $Height) { throw 'the new picture has an unexpected size' }
        # Reading the last row makes Windows decode the whole picture.
        $row = New-Object byte[] ($Width * 8)
        $frame.CopyPixels((New-Object Windows.Int32Rect(0, ($Height - 1), $Width, 1)), $row, $row.Length, 0)
        return $temp
    } catch {
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
        throw
    }
}

# Swaps the checked temp file in under the original name; restores the original on any problem.
function Switch-ImageFile([string]$Temp, [string]$Path, [string]$OriginalHash, [string]$NewHash, [string]$BackupPath) {
    if ((Get-PathHash $Path) -ne $OriginalHash) { throw 'another program changed the file while it was being processed' }
    $modified = [IO.File]::GetLastWriteTimeUtc($Path)
    $attributes = [IO.File]::GetAttributes($Path)
    if ($attributes -band [IO.FileAttributes]::ReadOnly) { [IO.File]::SetAttributes($Path, 'Normal') }
    $swapped = $false
    try {
        try { [IO.File]::Replace($Temp, $Path, [NullString]::Value) }
        catch {
            # Some USB and network drives can't use Replace; a plain rename works there.
            try { [ImgTools]::MoveOver($Temp, $Path) }
            catch { throw "the picture is in use or protected - close other programs and try again ($($_.Exception.GetBaseException().Message))" }
        }
        $swapped = $true
        if ((Get-PathHash $Path) -ne $NewHash) { throw 'the saved file does not match the new picture' }
        # Keeps the photo's place when sorting by date; not worth failing over.
        try { [IO.File]::SetLastWriteTimeUtc($Path, $modified) } catch { }
    } catch {
        # Put the original back only if this run removed or replaced it, so that
        # something another program has just saved is never overwritten.
        if (-not [IO.File]::Exists($Path) -or ($swapped -and (Get-PathHash $Path) -ne $OriginalHash)) {
            [IO.File]::Copy($BackupPath, $Path, $true)
        }
        throw
    } finally {
        if ([IO.File]::Exists($Path)) { try { [IO.File]::SetAttributes($Path, $attributes) } catch { } }
    }
}

# True when this file is already the half-size result of an earlier run.
function Test-DownsizedEarlier([string]$Path, [string]$Name, $Info, [string]$BackupDir, $Log) {
    if ($Log.Hashes.Contains((Get-PathHash $Path))) { return $true }
    if ($Log.Names.Contains($Name)) { return $false }  # a new or edited picture reusing an old name
    $backup = [IO.Path]::Combine($BackupDir, $Name)    # log lost: compare with the saved original
    if (-not [IO.File]::Exists($backup)) { return $false }
    $original = Read-ImageInfo $backup
    return $original -and [Math]::Ceiling($original.Width / 2.0) -eq $Info.Width -and [Math]::Ceiling($original.Height / 2.0) -eq $Info.Height
}

# -------------------------------- Main --------------------------------
function Invoke-Main {
    $folder = [IO.Path]::GetDirectoryName($env:IMGRESIZE_SELF)
    $backupDir = [IO.Path]::Combine($folder, $BackupName)
    $logPath = [IO.Path]::Combine($backupDir, $LogName)

    Say '==============================================================' 'White'
    Say '  IMAGE DOWNSIZER' 'White'
    Say "  Pictures with a side of $MinSide pixels or more (8K) are halved." 'White'
    Say "  Originals are saved first, in the `"$BackupName`" sub-folder." 'White'
    Say '  Please keep this window open until it says FINISHED.' 'White'
    Say '==============================================================' 'White'
    Say "Folder: $folder"

    Say-Step 1 'Checking what is needed'
    Say-Start 'Windows PowerShell'
    if ($PSVersionTable.PSVersion.Major -lt 5) { throw 'This Windows is too old. Please run Windows Update and try again.' }
    Say-Done "OK (version $($PSVersionTable.PSVersion))"
    Say-Start 'Windows picture tools'
    Add-Type -AssemblyName PresentationCore, WindowsBase
    Say-Done 'OK'
    Say-Start 'Preparing the resize engine'
    Add-Engine
    Say-Done 'ready'
    Say '      Nothing to install - everything needed is already part of Windows.'

    if ([IO.Path]::GetFileName($folder) -eq $BackupName) {
        throw "This is the backup folder. Copy the script into the folder that holds your pictures instead."
    }
    if ([IO.File]::Exists($backupDir)) {
        throw "A file called `"$BackupName`" is in the way. Please rename it and run the script again."
    }

    # Only one copy of the script may work on a folder at a time.
    $key = (Get-BytesHash ([Text.Encoding]::UTF8.GetBytes($folder.ToLowerInvariant()))).Replace('-', '')
    $mutex = New-Object Threading.Mutex($false, "Local\img-resize-$key")
    try { $free = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $free = $true }
    if (-not $free) { throw 'The script is already running for this folder. Wait for the other window to finish.' }

    Say-Step 2 'Looking for pictures'
    $log = @{ Hashes = New-Object 'Collections.Generic.HashSet[string]'
              Names  = New-Object 'Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase) }
    if ([IO.File]::Exists($logPath)) {
        try {
            foreach ($row in @(Import-Csv -LiteralPath $logPath -Encoding UTF8)) {
                [void]$log.Hashes.Add($row.ResizedSHA256)
                [void]$log.Names.Add($row.File)
            }
        } catch { Say "      (could not read $LogName - carrying on without it)" 'Yellow' }
    }

    Remove-Leftovers $folder
    Remove-Leftovers $backupDir
    $pictures = New-Object 'Collections.Generic.List[string]'
    $ignored = New-Object 'Collections.Generic.List[string]'
    foreach ($path in [IO.Directory]::GetFiles($folder)) {
        $name = [IO.Path]::GetFileName($path)
        try { if ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]'Hidden, System') { continue } } catch { }
        $extension = [IO.Path]::GetExtension($path).ToLowerInvariant()
        if ($Extensions -contains $extension) { $pictures.Add($path) }
        elseif ($OtherTypes -contains $extension) { $ignored.Add($name) }
    }
    $pictures.Sort([StringComparer]::CurrentCultureIgnoreCase)
    Say "      Found $($pictures.Count) JPG/PNG picture(s). Checking their sizes:"

    $candidates = New-Object 'Collections.Generic.List[object]'
    $small = 0; $earlier = 0; $skipped = 0
    foreach ($path in $pictures) {
        $name = [IO.Path]::GetFileName($path)
        Write-Host ('        ' + "$name ".PadRight(42, '.') + ' ') -NoNewline
        try {
            $info = Read-ImageInfo $path
            if (-not $info) { Say-Done 'skipped: not really a JPG or PNG inside' 'Yellow'; $skipped++; continue }
            $size = '{0} x {1}' -f $info.Width, $info.Height
            if ([Math]::Max($info.Width, $info.Height) -lt $MinSide) {
                Say-Done "$size  small enough" 'DarkGray'; $small++
            } elseif (Test-DownsizedEarlier $path $name $info $backupDir $log) {
                Say-Done "$size  already downsized earlier" 'DarkGray'; $earlier++
            } elseif ($problem = [ImgTools]::FindProblem([IO.File]::ReadAllBytes($path), $info.Format)) {
                Say-Done "$size  skipped: $problem" 'Yellow'; $skipped++
            } else {
                Say-Done "$size  NEEDS DOWNSIZING" 'Green'
                $candidates.Add((New-Object PSObject -Property @{ Path = $path; Name = $name; Format = $info.Format
                    Width = $info.Width; Height = $info.Height; Length = (New-Object IO.FileInfo $path).Length }))
            }
        } catch {
            Say-Done "skipped: cannot be read ($($_.Exception.GetBaseException().Message))" 'Yellow'; $skipped++
        }
    }
    if ($ignored.Count) { Say "      Ignored (only JPG and PNG are handled): $($ignored -join ', ')" 'Yellow' }
    Say "      Sub-folders are not touched."
    Say
    Say "      => Found $($candidates.Count) candidate(s) that need downsizing." 'White'

    if ($pictures.Count -eq 0) {
        Say '      No pictures here. Copy this script into the folder with your pictures.' 'Yellow'
        if ($folder -like '*\AppData\Local\Temp\*') { Say '      (Running from inside a ZIP file? Extract it first.)' 'Yellow' }
    }

    $done = 0; $failed = 0
    if ($candidates.Count -eq 0) {
        Say '      Nothing to downsize - no picture was changed.' 'White'
    } else {
        Say-Step 3 "Preparing the backup folder"
        Say-Start "Folder $BackupName"
        [void][IO.Directory]::CreateDirectory($backupDir)
        Say-Done 'ready'

        Say-Step 4 "Reducing size of $($candidates.Count) picture(s)"
        $number = 0
        foreach ($item in $candidates) {
            $number++
            Say
            Say ('  [{0}/{1}] {2}  ({3} x {4}, {5})' -f $number, $candidates.Count, $item.Name, $item.Width, $item.Height, (Format-Size $item.Length)) 'White'
            $temp = $null; $originalHash = $null; $backupPath = $null
            try {
                Say-Start 'Saving a copy of the original'
                $original = [IO.File]::ReadAllBytes($item.Path)
                $originalHash = Get-BytesHash $original
                $backupPath = Backup-Original $item.Path $originalHash $backupDir
                Say-Done "done -> $BackupName\$([IO.Path]::GetFileName($backupPath)) (verified)"

                Say-Start 'Reducing size'
                $newWidth = [int][Math]::Ceiling($item.Width / 2.0)
                $newHeight = [int][Math]::Ceiling($item.Height / 2.0)
                $resized = Get-HalvedImage $original $item.Format
                $temp = New-CheckedTempFile $folder $resized $newWidth $newHeight
                Say-Done "done -> $newWidth x $newHeight"

                Say-Start 'Saving under the same name'
                $newHash = Get-BytesHash $resized
                # Logged before the swap so an interrupted run can't halve a picture twice.
                try {
                    [pscustomobject]@{ Time = (Get-Date -Format s); File = $item.Name
                        Original = "$($item.Width)x$($item.Height)"; Resized = "${newWidth}x${newHeight}"
                        Backup = [IO.Path]::GetFileName($backupPath); OriginalSHA256 = $originalHash; ResizedSHA256 = $newHash } |
                        Export-Csv -LiteralPath $logPath -Append -NoTypeInformation -Encoding UTF8
                } catch { Write-Host "(note: could not write $LogName) " -NoNewline -ForegroundColor Yellow }
                Switch-ImageFile $temp $item.Path $originalHash $newHash $backupPath
                Say-Done "done ($(Format-Size $item.Length) -> $(Format-Size $resized.Length))"
                $done++
            } catch {
                Say-Done 'FAILED' 'Red'
                Say "      Reason: $($_.Exception.GetBaseException().Message)" 'Red'
                $unchanged = -not $backupPath   # nothing is touched before a backup exists
                if (-not $unchanged) { try { $unchanged = (Get-PathHash $item.Path) -eq $originalHash } catch { } }
                if ($unchanged) { Say '      The picture was not changed.' 'Yellow' }
                else { Say "      Your original is safe here: $backupPath" 'Yellow' }
                $failed++
            } finally {
                if ($temp) { try { [IO.File]::Delete($temp) } catch { } }   # a leftover is removed next run
                $original = $null; $resized = $null
                [GC]::Collect()
            }
        }
    }

    Say
    Say '==============================================================' 'White'
    Say ' FINISHED' 'White'
    Say "   Downsized now ............... $done" 'Green'
    Say "   Already downsized earlier ... $earlier"
    Say "   Small enough, not changed ... $small"
    Say "   Skipped ..................... $skipped" $(if ($skipped) { 'Yellow' } else { 'Gray' })
    Say "   Failed ...................... $failed" $(if ($failed) { 'Red' } else { 'Gray' })
    if ([IO.Directory]::Exists($backupDir)) {
        Say "   Originals are kept in: $backupDir"
        Say '   To undo, copy a picture from there back into this folder.'
    }
    Say '==============================================================' 'White'
    if ($failed) { return 1 }
    return 0
}

try {
    $code = Invoke-Main
} catch {
    Say
    Say "SOMETHING WENT WRONG: $($_.Exception.GetBaseException().Message)" 'Red'
    Say 'No original picture was deleted.' 'Yellow'
    $code = 1
}
exit $code
