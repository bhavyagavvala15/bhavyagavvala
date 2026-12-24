param(
    [string]$Profile = "movie-magic-new",
    [string]$Region = "ap-south-1",
    [string]$ApplicationName = "movie-magic",
    [string]$EnvironmentName = "movie-magic-prod"
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$AwsExe = (Get-Command aws).Source
$EbExe = Join-Path $RepoRoot ".venv\Scripts\eb.exe"
$BashExe = "C:\Users\prani\AppData\Local\Programs\Git\bin\bash.exe"
$CloudFrontTemplate = Join-Path $PSScriptRoot "cloudfront_distribution.json"
$GitCmdDir = "C:\Users\prani\AppData\Local\Programs\Git\cmd"
if (Test-Path (Join-Path $GitCmdDir "git.exe")) {
    $env:PATH = "$GitCmdDir;$env:PATH"
}

function Invoke-Aws {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Arguments)
    & $AwsExe @Arguments --profile $Profile --no-cli-pager
    if ($LASTEXITCODE -ne 0) {
        throw "AWS CLI command failed: aws $($Arguments -join ' ')"
    }
}

Write-Host "Verifying AWS profile $Profile..."
$Caller = Invoke-Aws sts get-caller-identity --region $Region | ConvertFrom-Json
$AccountId = $Caller.Account
Write-Host "Verified AWS account $AccountId."

Write-Host "Checking service access..."
Invoke-Aws dynamodb list-tables --region $Region | Out-Null
Invoke-Aws sns list-topics --region $Region | Out-Null

Write-Host "Provisioning IAM, DynamoDB and SNS..."
$RepoUnix = $RepoRoot.Replace("\", "/")
& $BashExe -lc "cd '$RepoUnix' && AWS_PROFILE='$Profile' AWS_REGION='$Region' ./aws/setup_aws.sh"
if ($LASTEXITCODE -ne 0) {
    throw "AWS resource provisioning failed."
}

$TopicArn = Invoke-Aws sns list-topics --region $Region |
    ConvertFrom-Json |
    ForEach-Object {
        $_.Topics |
            Where-Object { $_.TopicArn -like "*:MovieMagic-Notifications" } |
            Select-Object -First 1 -ExpandProperty TopicArn
    }
if (-not $TopicArn) {
    throw "MovieMagic-Notifications SNS topic was not found."
}

Write-Host "Initializing Elastic Beanstalk..."
& $EbExe init $ApplicationName `
    --profile $Profile `
    --region $Region `
    --platform "Python 3.13 running on 64bit Amazon Linux 2023" `
    --tags "Project=MovieMagic"
if ($LASTEXITCODE -ne 0) {
    throw "Elastic Beanstalk initialization failed."
}

$EnvironmentExists = Invoke-Aws elasticbeanstalk describe-environments `
    --region $Region `
    --environment-names $EnvironmentName |
    ConvertFrom-Json |
    ForEach-Object {
        $_.Environments | Where-Object { $_.Status -ne "Terminated" }
    }

if ($EnvironmentExists) {
    Write-Host "Deploying updates to existing environment $EnvironmentName..."
    & $EbExe deploy $EnvironmentName --profile $Profile --region $Region
} else {
    Write-Host "Creating single-instance environment $EnvironmentName..."
    & $EbExe create $EnvironmentName `
        --profile $Profile `
        --region $Region `
        --platform "Python 3.13 running on 64bit Amazon Linux 2023" `
        --instance_profile "aws-elasticbeanstalk-ec2-role" `
        --service-role "aws-elasticbeanstalk-service-role" `
        --instance_type "t3.micro" `
        --single `
        --tags "Project=MovieMagic"
}
if ($LASTEXITCODE -ne 0) {
    throw "Elastic Beanstalk deployment failed."
}

$SecretKeyBytes = New-Object byte[] 32
$RandomGenerator = [Security.Cryptography.RandomNumberGenerator]::Create()
try {
    $RandomGenerator.GetBytes($SecretKeyBytes)
} finally {
    $RandomGenerator.Dispose()
}
$SecretKey = [Convert]::ToBase64String($SecretKeyBytes)
$EnvironmentOptions = @{
    EnvironmentName = $EnvironmentName
    OptionSettings = @(
        @{
            Namespace = "aws:elasticbeanstalk:application:environment"
            OptionName = "APP_MODE"
            Value = "aws"
        },
        @{
            Namespace = "aws:elasticbeanstalk:application:environment"
            OptionName = "AWS_REGION"
            Value = $Region
        },
        @{
            Namespace = "aws:elasticbeanstalk:application:environment"
            OptionName = "SNS_TOPIC_ARN"
            Value = $TopicArn
        },
        @{
            Namespace = "aws:elasticbeanstalk:application:environment"
            OptionName = "SECRET_KEY"
            Value = $SecretKey
        }
    )
}
$EnvironmentJson = Join-Path $env:TEMP "movie-magic-eb-env.json"
[IO.File]::WriteAllText(
    $EnvironmentJson,
    ($EnvironmentOptions | ConvertTo-Json -Depth 8),
    [Text.UTF8Encoding]::new($false)
)
try {
    Invoke-Aws elasticbeanstalk update-environment `
        --region $Region `
        --cli-input-json "file://$EnvironmentJson" | Out-Null
    Invoke-Aws elasticbeanstalk wait environment-updated `
        --region $Region `
        --environment-names $EnvironmentName
} finally {
    Remove-Item -Force $EnvironmentJson -ErrorAction SilentlyContinue
}

$OriginDomain = Invoke-Aws elasticbeanstalk describe-environments `
    --region $Region `
    --environment-names $EnvironmentName |
    ConvertFrom-Json |
    ForEach-Object { $_.Environments[0].CNAME }

if (-not $OriginDomain) {
    throw "Elastic Beanstalk environment CNAME was not found."
}

$ExistingDistribution = Invoke-Aws cloudfront list-distributions `
    --region us-east-1 |
    ConvertFrom-Json |
    ForEach-Object {
        $_.DistributionList.Items |
            Where-Object { $_.Comment -eq "Movie Magic HTTPS" } |
            Select-Object -First 1
    }

if ($ExistingDistribution) {
    $DistributionId = $ExistingDistribution.Id
    $CloudFrontDomain = $ExistingDistribution.DomainName
} else {
    $CallerReference = "movie-magic-$([guid]::NewGuid().ToString())"
    $CloudFrontJson = Join-Path $env:TEMP "movie-magic-cloudfront.json"
    $CloudFrontConfig = (Get-Content -Raw $CloudFrontTemplate).
        Replace("__CALLER_REFERENCE__", $CallerReference).
        Replace("__ORIGIN_DOMAIN__", $OriginDomain)
    [IO.File]::WriteAllText(
        $CloudFrontJson,
        $CloudFrontConfig,
        [Text.UTF8Encoding]::new($false)
    )
    try {
        $Distribution = Invoke-Aws cloudfront create-distribution `
            --region us-east-1 `
            --distribution-config "file://$CloudFrontJson" |
            ConvertFrom-Json
        $DistributionId = $Distribution.Distribution.Id
        $CloudFrontDomain = $Distribution.Distribution.DomainName
    } finally {
        Remove-Item -Force $CloudFrontJson -ErrorAction SilentlyContinue
    }
    Invoke-Aws cloudfront wait distribution-deployed `
        --region us-east-1 `
        --id $DistributionId
}

$HttpsUrl = "https://$CloudFrontDomain"
Write-Host "Movie Magic HTTPS URL: $HttpsUrl"
Write-Host "CloudFront distribution: $DistributionId"
Write-Host "Elastic Beanstalk origin: http://$OriginDomain"
