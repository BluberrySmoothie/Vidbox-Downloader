param([string]$Url, [string]$Referer, [string]$RangeHeader, [switch]$Worker)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

function Invoke-VidboxRequest {
param([string]$RequestUrl, [string]$RequestReferer, [string]$RequestRange, [string]$OutputFile, [string]$RequestMethod = 'GET')
try {
    $headers = @{}
    if ($RequestReferer) {
        $headers.Referer = $RequestReferer.TrimEnd('/') + '/'
        $headers.Origin = $RequestReferer.TrimEnd('/')
    }
    if ($RequestRange) { $headers.Range = $RequestRange }
    $requestArgs = @{ UseBasicParsing = $true; Uri = $RequestUrl; Headers = $headers; TimeoutSec = 25; MaximumRedirection = 5 }
    $requestArgs.Method = $RequestMethod
    if ($OutputFile) { $requestArgs.OutFile = $OutputFile; $requestArgs.PassThru = $true }
    $response = Invoke-WebRequest @requestArgs
    # The segment server labels binary MPEG-TS as text/html. Reading Content
    # would decode and corrupt those bytes; RawContentStream preserves them.
    if ($OutputFile) { $bodyLength = (Get-Item -LiteralPath $OutputFile).Length }
    else { $bytes = $response.RawContentStream.ToArray(); $bodyLength = $bytes.Length }
    if ($bodyLength -gt 33554432) { throw 'Oversized player response.' }
    $responseHeaders = @{ 'Content-Length' = [string]$bodyLength }
    foreach ($name in @('Content-Type','Content-Range','Accept-Ranges','Last-Modified')) {
        if ($response.Headers[$name]) { $responseHeaders[$name] = ($response.Headers[$name] -join ', ') }
    }
    $responseData = @{ status = [int]$response.StatusCode; headers = $responseHeaders }
    if (-not $OutputFile) { $responseData.body = [Convert]::ToBase64String($bytes) }
    return $responseData
} catch {
    $statusCode = 0
    if ($_.Exception.Response) {
        $statusCode = [int]$_.Exception.Response.StatusCode
    }
    return @{ status = $statusCode; body = '' }
}
}

if ($Worker) {
    while ($null -ne ($requestLine = [Console]::ReadLine())) {
        try {
            $requestData = $requestLine | ConvertFrom-Json
            $requestMethod = if ($requestData.method) { [string]$requestData.method } else { 'GET' }
            $responseData = Invoke-VidboxRequest -RequestUrl $requestData.url -RequestReferer $requestData.referer -RequestRange $requestData.range -OutputFile $requestData.output -RequestMethod $requestMethod
        } catch { $responseData = @{ status = 0; body = '' } }
        [Console]::WriteLine(($responseData | ConvertTo-Json -Compress -Depth 5))
    }
} else {
    $responseData = Invoke-VidboxRequest -RequestUrl $Url -RequestReferer $Referer -RequestRange $RangeHeader
    $responseData | ConvertTo-Json -Compress -Depth 5
    if ($responseData.status -notin @(200,206)) { exit 1 }
}
