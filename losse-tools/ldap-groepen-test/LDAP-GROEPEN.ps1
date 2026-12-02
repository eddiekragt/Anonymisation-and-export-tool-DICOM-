param(
    [string]$Server = 'ldap.example.invalid',
    [int]$Port = 0,
    [ValidateSet('Auto','StartTLS','LDAPS')][string]$TlsMode = 'Auto',
    [string]$Realm = 'example.invalid',
    [string]$SearchBase = 'DC=example,DC=invalid',
    [switch]$VerifyCertificate
)

$ErrorActionPreference = 'Stop'
$logDirectory = Join-Path $PSScriptRoot 'logs'
New-Item $logDirectory -ItemType Directory -Force | Out-Null
$logPath = Join-Path $logDirectory ("ldap-test-{0}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
Start-Transcript -Path $logPath -Force | Out-Null

function Write-Step([string]$Text) { Write-Host "`n== $Text ==" -ForegroundColor Cyan }
function Escape-LdapFilter([string]$Value) {
    $builder = [System.Text.StringBuilder]::new()
    foreach ($character in $Value.ToCharArray()) {
        switch ([int]$character) {
            0 { [void]$builder.Append('\00') }
            40 { [void]$builder.Append('\28') }
            41 { [void]$builder.Append('\29') }
            42 { [void]$builder.Append('\2a') }
            92 { [void]$builder.Append('\5c') }
            default { [void]$builder.Append($character) }
        }
    }
    $builder.ToString()
}
function Find-LdapAttributeName($Attributes,[string]$RequestedName) {
    foreach ($actualName in $Attributes.AttributeNames) {
        if ([string]::Equals([string]$actualName,$RequestedName,[System.StringComparison]::OrdinalIgnoreCase)) {
            return [string]$actualName
        }
    }
    return $null
}

try {
    Write-Host 'DICOM LDAP/AD group test' -ForegroundColor Green
    if ($TlsMode -eq 'Auto') {
        $choice = Read-Host 'Choose TLS method: 1 = StartTLS on 389, 2 = direct LDAPS on 636 [1]'
        $TlsMode = if ($choice -eq '2') { 'LDAPS' } else { 'StartTLS' }
    }
    if ($Port -le 0) { $Port = if ($TlsMode -eq 'LDAPS') { 636 } else { 389 } }
    Write-Host "Server=$Server port=$Port TLS_method=$TlsMode certificate_validation=$($VerifyCertificate.IsPresent)"
    Write-Host "Realm=$Realm search_base=$SearchBase login_attribute=sAMAccountName"

    Write-Step 'DNS resolution'
    $addresses = [System.Net.Dns]::GetHostAddresses($Server)
    if (-not $addresses) { throw "DNS returns no address for $Server." }
    Write-Host "[OK] $Server -> $($addresses.IPAddressToString -join ', ')"

    Write-Step 'TCP connection'
    $tcp = [System.Net.Sockets.TcpClient]::new()
    $connect = $tcp.BeginConnect($Server,$Port,$null,$null)
    if (-not $connect.AsyncWaitHandle.WaitOne(5000)) { $tcp.Close(); throw "TCP $Port does not respond within five seconds." }
    $tcp.EndConnect($connect);$tcp.Close()
    Write-Host "[OK] TCP $Port reachable"

    Write-Step 'Credentials'
    $suggested = if ($env:USERNAME) { "$($env:USERNAME)@$Realm" } else { "user@$Realm" }
    $credential = Get-Credential -UserName $suggested -Message 'Enter an AD account. The password is not stored or logged.'
    if (-not $credential) { throw 'No credentials provided.' }
    $login = $credential.UserName
    $accountName = ($login -split '@')[0]
    if ($accountName -match '\\') { $accountName = ($accountName -split '\\')[-1] }
    Write-Host "Account=$login search_value=$accountName"

    Write-Step 'StartTLS and LDAP bind'
    Add-Type -AssemblyName System.DirectoryServices.Protocols
    $identifier = [System.DirectoryServices.Protocols.LdapDirectoryIdentifier]::new($Server,$Port,$false,$false)
    $connection = [System.DirectoryServices.Protocols.LdapConnection]::new($identifier)
    $connection.AuthType = [System.DirectoryServices.Protocols.AuthType]::Basic
    $connection.Credential = $credential.GetNetworkCredential()
    $connection.Timeout = [TimeSpan]::FromSeconds(15)
    $connection.SessionOptions.ProtocolVersion = 3
    $connection.SessionOptions.SecureSocketLayer = ($TlsMode -eq 'LDAPS')
    $script:observedCertificate = $null
    if (-not $VerifyCertificate) {
        $connection.SessionOptions.VerifyServerCertificate = {
            param($ldapConnection,$certificate)
            $script:observedCertificate = [System.Security.Cryptography.X509Certificates.X509Certificate2]::new($certificate)
            return $true
        }
        Write-Warning 'Certificate validation is disabled, in line with the supplied configuration.'
    }
    if ($TlsMode -eq 'StartTLS') { $connection.SessionOptions.StartTransportLayerSecurity($null) }
    Write-Host "[OK] $TlsMode active"
    $connection.Bind()
    Write-Host '[OK] LDAP bind succeeded'
    if ($script:observedCertificate) {
        Write-Host "TLS certificate subject=$($script:observedCertificate.Subject) issuer=$($script:observedCertificate.Issuer) valid_from=$($script:observedCertificate.NotBefore.ToString('s')) valid_to=$($script:observedCertificate.NotAfter.ToString('s')) thumbprint=$($script:observedCertificate.Thumbprint)"
    }

    Write-Step 'Looking up AD account'
    $filter = "(&(objectCategory=person)(objectClass=user)(sAMAccountName=$(Escape-LdapFilter $accountName)))"
    [string[]]$attributes = @('distinguishedName','sAMAccountName','userPrincipalName','givenName','sn','displayName','mail','memberOf','userAccountControl')
    $request = [System.DirectoryServices.Protocols.SearchRequest]::new($SearchBase,$filter,[System.DirectoryServices.Protocols.SearchScope]::Subtree,[string[]]$attributes)
    $response = [System.DirectoryServices.Protocols.SearchResponse]$connection.SendRequest($request)
    Write-Host "Results=$($response.Entries.Count) result_code=$($response.ResultCode)"
    if ($response.Entries.Count -eq 0) { throw 'Bind works, but the account was not found under the configured search base.' }
    foreach ($entry in $response.Entries) {
        Write-Host "DN=$($entry.DistinguishedName)"
        Write-Host "Returned_attribute_names=$(@($entry.Attributes.AttributeNames) -join '; ')"
        foreach ($name in $attributes) {
            $actualName = Find-LdapAttributeName $entry.Attributes $name
            if (-not $actualName) { Write-Host "  $name=<not returned>";continue }
            $values = @($entry.Attributes[$actualName].GetValues([string]))
            if ($name -eq 'memberOf') { Write-Host "  memberOf_count=$($values.Count)"; $values | ForEach-Object { Write-Host "    $_" } }
            else { Write-Host "  $name=$($values -join '; ')" }
        }

        Write-Step 'Retrieving memberOf like Get-ADUser and following nested groups'
        $userDn = $entry.DistinguishedName
        $nestedFilter = "(&(objectCategory=group)(member:1.2.840.113556.1.4.1941:=$(Escape-LdapFilter $userDn)))"
        [string[]]$groupAttributes = @('cn','distinguishedName','description')
        $groupRequest = [System.DirectoryServices.Protocols.SearchRequest]::new($SearchBase,$nestedFilter,[System.DirectoryServices.Protocols.SearchScope]::Subtree,[string[]]$groupAttributes)
        $groupResponse = [System.DirectoryServices.Protocols.SearchResponse]$connection.SendRequest($groupRequest)
        $groups = foreach ($group in $groupResponse.Entries) {
            $cnKey = Find-LdapAttributeName $group.Attributes 'cn'
            $descriptionKey = Find-LdapAttributeName $group.Attributes 'description'
            $commonName = if ($cnKey) { [string]$group.Attributes[$cnKey][0] } else { $group.DistinguishedName }
            $description = if ($descriptionKey) { [string]$group.Attributes[$descriptionKey][0] } else { '' }
            [PSCustomObject]@{ Name=$commonName; Description=$description; DistinguishedName=$group.DistinguishedName }
        }
        $serverSideCount = @($groups).Count

        # Same basis as Get-ADUser -Properties MemberOf: start at the direct
        # memberOf DNs and then follow each group's parent memberOf attribute.
        $directGroupDns = @()
        $memberOfKey = Find-LdapAttributeName $entry.Attributes 'memberOf'
        if ($memberOfKey) { $directGroupDns = @($entry.Attributes[$memberOfKey].GetValues([string])) }
        Write-Host "Direct_memberOf_count=$($directGroupDns.Count)"
        $pending = [System.Collections.Generic.Queue[string]]::new()
        foreach ($dn in $directGroupDns) { if ($dn) { $pending.Enqueue($dn) } }
        $seen = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
        $clientGroups = @()
        while ($pending.Count -gt 0) {
            $groupDn = $pending.Dequeue()
            if (-not $seen.Add($groupDn)) { continue }
            try {
                [string[]]$singleGroupAttributes = @('cn','description','memberOf')
                $singleRequest = [System.DirectoryServices.Protocols.SearchRequest]::new($groupDn,'(objectClass=group)',[System.DirectoryServices.Protocols.SearchScope]::Base,[string[]]$singleGroupAttributes)
                $singleResponse = [System.DirectoryServices.Protocols.SearchResponse]$connection.SendRequest($singleRequest)
                if ($singleResponse.Entries.Count -eq 0) { Write-Warning "Group DN not readable: $groupDn";continue }
                $groupEntry = $singleResponse.Entries[0]
                $cnKey = Find-LdapAttributeName $groupEntry.Attributes 'cn'
                $descriptionKey = Find-LdapAttributeName $groupEntry.Attributes 'description'
                $parentKey = Find-LdapAttributeName $groupEntry.Attributes 'memberOf'
                $commonName = if ($cnKey) { [string]$groupEntry.Attributes[$cnKey][0] } else { $groupDn }
                $description = if ($descriptionKey) { [string]$groupEntry.Attributes[$descriptionKey][0] } else { '' }
                $clientGroups += [PSCustomObject]@{ Name=$commonName; Description=$description; DistinguishedName=$groupDn }
                if ($parentKey) {
                    foreach ($parentDn in $groupEntry.Attributes[$parentKey].GetValues([string])) { if ($parentDn -and -not $seen.Contains($parentDn)) { $pending.Enqueue($parentDn) } }
                }
            } catch {
                Write-Warning "Group could not be read: $groupDn; error=$($_.Exception.Message)"
            }
        }
        $allGroups = @($groups)+@($clientGroups)
        $groups = @($allGroups | Sort-Object DistinguishedName -Unique | Sort-Object Name)
        Write-Host "Server_chain_count=$serverSideCount recursive_from_memberOf_count=$($clientGroups.Count) total_unique=$($groups.Count) result_code=$($groupResponse.ResultCode)"
        Write-Host "`nALL GROUPS OF $accountName" -ForegroundColor Green
        foreach ($group in $groups) {
            Write-Host "  $($group.Name)" -ForegroundColor Yellow
            if ($group.Description) { Write-Host "    Description=$($group.Description)" }
            Write-Host "    DN=$($group.DistinguishedName)"
        }
        if ($groups.Count -eq 0) { Write-Warning 'No groups found. Check memberOf_count, Direct_memberOf_count and Returned_attribute_names in the log.' }
    }
    $connection.Dispose()
    Write-Host "`nLDAP SIGN-IN AND GROUP LOOKUP SUCCEEDED" -ForegroundColor Green
    Write-Host "Log: $logPath"
    Stop-Transcript | Out-Null
    exit 0
} catch {
    Write-Host "`n[ERROR] $($_.Exception.GetType().FullName): $($_.Exception.Message)" -ForegroundColor Red
    if ($_.Exception.InnerException) { Write-Host "InnerException: $($_.Exception.InnerException.Message)" }
    Write-Host "Log: $logPath"
    try { Stop-Transcript | Out-Null } catch { }
    exit 1
}
