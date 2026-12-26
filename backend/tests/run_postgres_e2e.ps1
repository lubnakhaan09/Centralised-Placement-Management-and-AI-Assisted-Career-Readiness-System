$ErrorActionPreference = 'Stop'

$docker = Get-Command docker -ErrorAction SilentlyContinue
if (-not $docker) {
    throw 'Docker CLI is unavailable. PostgreSQL E2E was not started; no database was modified.'
}

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$composeFile = Join-Path $repoRoot 'backend/docker-compose.postgres-test.yml'
$suffix = [Guid]::NewGuid().ToString('N').Substring(0, 12)
$project = "campusconnect-resume-analyzer-test-$suffix"
$database = "resume_analyzer_test_$suffix"
$username = 'resume_analyzer_test'
$randomBytes = New-Object byte[] 32
$randomGenerator = [Security.Cryptography.RandomNumberGenerator]::Create()
$randomGenerator.GetBytes($randomBytes)
$randomGenerator.Dispose()
$password = [BitConverter]::ToString($randomBytes).Replace('-', '')
$tempPath = Join-Path $repoRoot "backend/.postgres-pytest-$suffix"
$composeMayExist = $false

if ($project -notmatch '^campusconnect-resume-analyzer-test-[0-9a-f]{12}$' -or
    $database -notmatch '^resume_analyzer_test_[0-9a-f]{12}$') {
    throw 'Generated test identifiers did not pass the disposable-resource safety check.'
}

$managedEnvironment = @(
    'POSTGRES_TEST_DB', 'POSTGRES_TEST_USER', 'POSTGRES_TEST_PASSWORD',
    'RESUME_ANALYZER_TEST_DATABASE_URL', 'RESUME_ANALYZER_POSTGRES_DISPOSABLE'
)
$priorEnvironment = @{}
foreach ($name in $managedEnvironment) {
    $priorEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
$env:POSTGRES_TEST_DB = $database
$env:POSTGRES_TEST_USER = $username
$env:POSTGRES_TEST_PASSWORD = $password
$env:RESUME_ANALYZER_POSTGRES_DISPOSABLE = $suffix

try {
    $composeMayExist = $true
    & $docker.Source compose --project-name $project --file $composeFile up --detach --wait
    if ($LASTEXITCODE -ne 0) { throw "Docker Compose startup failed with exit code $LASTEXITCODE." }

    # Inspect the generated project-scoped container directly instead of
    # parsing `docker compose port` or relying on `compose ps -q` formatting.
    $containerName = "${project}-postgres-1"
    $labelJson = & $docker.Source inspect --format '{{json .Config.Labels}}' $containerName
    if ($LASTEXITCODE -ne 0 -or -not $labelJson) {
        throw 'Could not inspect the PostgreSQL container generated for this disposable Compose project.'
    }
    try { $containerLabels = $labelJson | ConvertFrom-Json -ErrorAction Stop }
    catch { throw 'Docker returned invalid Compose labels for the PostgreSQL test container.' }
    if ($containerLabels.'com.docker.compose.project' -ne $project -or
        $containerLabels.'com.docker.compose.service' -ne 'postgres') {
        throw 'The inspected PostgreSQL container does not belong to this generated disposable Compose project.'
    }

    # HostConfig retains an empty HostPort for Compose's dynamically allocated
    # mapping; NetworkSettings contains the assigned runtime port.
    $bindingJson = & $docker.Source inspect --format '{{json .NetworkSettings.Ports}}' $containerName
    if ($LASTEXITCODE -ne 0 -or -not $bindingJson) {
        throw 'Could not inspect the PostgreSQL test container port binding.'
    }
    try { $portBindings = $bindingJson | ConvertFrom-Json -ErrorAction Stop }
    catch { throw 'Docker returned invalid port-binding data for the PostgreSQL test container.' }

    $postgresBindingProperty = $portBindings.PSObject.Properties['5432/tcp']
    $postgresBindings = @()
    if ($null -ne $postgresBindingProperty) {
        $postgresBindings = @($postgresBindingProperty.Value)
    }
    $bindingCount = 0
    $port = $null
    $invalidBindings = @()
    foreach ($binding in $postgresBindings) {
        $bindingCount++
        $hostIp = ([string]$binding.HostIp).Trim()
        # Accept only literal loopback addresses; do not accept wildcard or
        # non-loopback bindings. The connection URL below uses IPv4 loopback.
        $isLoopback = $hostIp -in @('127.0.0.1', '::1')
        $hostPort = [string]$binding.HostPort
        $portIsValid = $hostPort -match '^\d{1,5}$' -and
            [int]$hostPort -ge 1 -and [int]$hostPort -le 65535
        if (-not $isLoopback -or -not $portIsValid) {
            $invalidBindings += "$hostIp`:$hostPort"
        }
        elseif ($hostIp -eq '127.0.0.1') {
            $port = $hostPort
        }
    }
    if ($null -eq $postgresBindingProperty -or $bindingCount -lt 1 -or
        $invalidBindings.Count -gt 0 -or [string]::IsNullOrWhiteSpace($port)) {
        $observed = ($postgresBindings | ForEach-Object { "$($_.HostIp):$($_.HostPort)" }) -join ', '
        throw "Could not verify a localhost-only PostgreSQL port binding (observed: '$observed'; invalid bindings: '$($invalidBindings -join ', ')'; binding count: $bindingCount; selected IPv4 port: '$port')."
    }

    & $docker.Source compose --project-name $project --file $composeFile exec --no-TTY postgres `
        psql -v ON_ERROR_STOP=1 -U $username -d $database -f /schema/placement_management_v1.sql
    if ($LASTEXITCODE -ne 0) { throw 'Loading the canonical CampusConnect SQL schema failed.' }

    & $docker.Source compose --project-name $project --file $composeFile exec --no-TTY postgres `
        psql -v ON_ERROR_STOP=1 -U $username -d $database -f /schema/001_resume_analyzer_persistence.sql
    if ($LASTEXITCODE -ne 0) { throw 'Applying the Resume Analyzer migration to the disposable test database failed.' }

    $env:RESUME_ANALYZER_TEST_DATABASE_URL = "postgresql+psycopg://${username}:${password}@127.0.0.1:${port}/${database}"
    $venvPython = Join-Path $repoRoot 'backend/.venv/Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
        throw 'Backend virtualenv is missing; install backend/requirements.txt before running PostgreSQL E2E.'
    }
    & $venvPython -m pytest (Join-Path $repoRoot 'backend/tests') -q --basetemp $tempPath -p no:cacheprovider
    if ($LASTEXITCODE -ne 0) { throw "PostgreSQL Resume Analyzer tests failed with exit code $LASTEXITCODE." }
}
finally {
    try {
        # Compose needs the generated POSTGRES_TEST_* values to resolve its
        # configuration, so tear down the uniquely named project before restoring them.
        if ($composeMayExist -and $project -match '^campusconnect-resume-analyzer-test-[0-9a-f]{12}$') {
            & $docker.Source compose --project-name $project --file $composeFile down --volumes --remove-orphans
            if ($LASTEXITCODE -ne 0) { Write-Warning 'Disposable Compose cleanup reported an error; inspect only the generated test project.' }
        }
    }
    finally {
        foreach ($name in $managedEnvironment) {
            $previous = $priorEnvironment[$name]
            if ($null -eq $previous) { Remove-Item "Env:$name" -ErrorAction SilentlyContinue }
            else { [Environment]::SetEnvironmentVariable($name, $previous, 'Process') }
        }

        if (Test-Path -LiteralPath $tempPath) {
            $resolvedTemp = (Resolve-Path -LiteralPath $tempPath).Path
            $backendRoot = (Resolve-Path (Join-Path $repoRoot 'backend')).Path
            if ($resolvedTemp.StartsWith($backendRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase) -and
                (Split-Path -Leaf $resolvedTemp) -eq ".postgres-pytest-$suffix") {
                Remove-Item -LiteralPath $resolvedTemp -Recurse -Force
            }
        }
    }
}
