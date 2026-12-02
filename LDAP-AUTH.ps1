$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)

function Escape-LdapFilter([string]$Value) {
    $builder = [System.Text.StringBuilder]::new()
    foreach ($character in $Value.ToCharArray()) {
        switch ([int]$character) {
            0 { [void]$builder.Append('\00') };40 { [void]$builder.Append('\28') }
            41 { [void]$builder.Append('\29') };42 { [void]$builder.Append('\2a') }
            92 { [void]$builder.Append('\5c') };default { [void]$builder.Append($character) }
        }
    }
    $builder.ToString()
}
function Find-AttributeName($Attributes,[string]$RequestedName) {
    foreach ($actualName in $Attributes.AttributeNames) {
        if ([string]::Equals([string]$actualName,$RequestedName,[System.StringComparison]::OrdinalIgnoreCase)) { return [string]$actualName }
    }
    return $null
}
function Result($Value,[int]$Code) {
    $Value | ConvertTo-Json -Compress -Depth 5
    exit $Code
}

try {
    $inputData = ([Console]::In.ReadToEnd() | ConvertFrom-Json)
    if (-not $inputData.username -or -not $inputData.password) { throw 'Username and password are missing.' }
    $accountName = ([string]$inputData.username -split '@')[0]
    if ($accountName -match '\\') { $accountName = ($accountName -split '\\')[-1] }
    $login = if ([string]$inputData.username -match '[@\\]') { [string]$inputData.username } else { "$accountName@$($inputData.realm)" }
    $secure = ConvertTo-SecureString ([string]$inputData.password) -AsPlainText -Force
    $credential = [PSCredential]::new($login,$secure)

    Add-Type -AssemblyName System.DirectoryServices.Protocols
    $identifier = [System.DirectoryServices.Protocols.LdapDirectoryIdentifier]::new([string]$inputData.server,[int]$inputData.port,$false,$false)
    $connection = [System.DirectoryServices.Protocols.LdapConnection]::new($identifier)
    $connection.AuthType = [System.DirectoryServices.Protocols.AuthType]::Basic
    $connection.Credential = $credential.GetNetworkCredential()
    $connection.Timeout = [TimeSpan]::FromSeconds(15)
    $connection.SessionOptions.ProtocolVersion = 3
    $connection.SessionOptions.SecureSocketLayer = ([string]$inputData.tlsMode -eq 'LDAPS')
    if (-not [bool]$inputData.verifyCertificate) {
        $connection.SessionOptions.VerifyServerCertificate = { param($c,$certificate) return $true }
    } elseif ($inputData.caCertificatePath) {
        $trustedCa = [System.Security.Cryptography.X509Certificates.X509Certificate2]::new([string]$inputData.caCertificatePath)
        $trustedThumbprint = $trustedCa.Thumbprint
        $connection.SessionOptions.VerifyServerCertificate = {
            param($c,$certificate)
            try {
                $remote = [System.Security.Cryptography.X509Certificates.X509Certificate2]::new($certificate)
                $chain = [System.Security.Cryptography.X509Certificates.X509Chain]::new()
                $chain.ChainPolicy.RevocationMode = [System.Security.Cryptography.X509Certificates.X509RevocationMode]::NoCheck
                $chain.ChainPolicy.VerificationFlags = [System.Security.Cryptography.X509Certificates.X509VerificationFlags]::AllowUnknownCertificateAuthority
                [void]$chain.ChainPolicy.ExtraStore.Add($trustedCa)
                if (-not $chain.Build($remote)) { return $false }
                $root = $chain.ChainElements[$chain.ChainElements.Count - 1].Certificate
                return $root.Thumbprint -eq $trustedThumbprint
            } catch { return $false }
        }
    }
    if ([string]$inputData.tlsMode -eq 'StartTLS') { $connection.SessionOptions.StartTransportLayerSecurity($null) }
    $connection.Bind()

    [string[]]$userAttributes = @('sAMAccountName','displayName','memberOf','userAccountControl')
    $filter = "(&(objectCategory=person)(objectClass=user)(sAMAccountName=$(Escape-LdapFilter $accountName)))"
    $request = [System.DirectoryServices.Protocols.SearchRequest]::new([string]$inputData.searchBase,$filter,[System.DirectoryServices.Protocols.SearchScope]::Subtree,[string[]]$userAttributes)
    $response = [System.DirectoryServices.Protocols.SearchResponse]$connection.SendRequest($request)
    if ($response.Entries.Count -ne 1) { throw "Account search returned $($response.Entries.Count) results." }
    $entry = $response.Entries[0]
    $samKey = Find-AttributeName $entry.Attributes 'sAMAccountName'
    $displayKey = Find-AttributeName $entry.Attributes 'displayName'
    $controlKey = Find-AttributeName $entry.Attributes 'userAccountControl'
    $memberKey = Find-AttributeName $entry.Attributes 'memberOf'
    if ($controlKey -and (([int]$entry.Attributes[$controlKey][0] -band 2) -ne 0)) { throw 'This AD account is disabled.' }
    $directDns = @();if ($memberKey) { $directDns = @($entry.Attributes[$memberKey].GetValues([string])) }
    $pending = [System.Collections.Generic.Queue[string]]::new();foreach ($dn in $directDns) { if ($dn) { $pending.Enqueue($dn) } }
    $seen = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    $names = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    [string[]]$groupAttributes = @('cn','memberOf')
    while ($pending.Count -gt 0) {
        $groupDn = $pending.Dequeue();if (-not $seen.Add($groupDn)) { continue }
        try {
            $groupRequest = [System.DirectoryServices.Protocols.SearchRequest]::new($groupDn,'(objectClass=group)',[System.DirectoryServices.Protocols.SearchScope]::Base,[string[]]$groupAttributes)
            $groupResponse = [System.DirectoryServices.Protocols.SearchResponse]$connection.SendRequest($groupRequest)
            if ($groupResponse.Entries.Count -eq 0) { continue }
            $groupEntry = $groupResponse.Entries[0]
            $cnKey = Find-AttributeName $groupEntry.Attributes 'cn';$parentKey = Find-AttributeName $groupEntry.Attributes 'memberOf'
            if ($cnKey) { [void]$names.Add([string]$groupEntry.Attributes[$cnKey][0]) }
            if ($parentKey) { foreach ($parent in $groupEntry.Attributes[$parentKey].GetValues([string])) { if ($parent -and -not $seen.Contains($parent)) { $pending.Enqueue($parent) } } }
        } catch { }
    }
    $result = [ordered]@{ok=$true;username=$(if ($samKey) {[string]$entry.Attributes[$samKey][0]} else {$accountName});displayName=$(if ($displayKey) {[string]$entry.Attributes[$displayKey][0]} else {$accountName});directGroupCount=$directDns.Count;groupNames=@($names);groupDns=@($seen)}
    $connection.Dispose();Result $result 0
} catch {
    Result ([ordered]@{ok=$false;errorType=$_.Exception.GetType().Name;error=$_.Exception.Message}) 1
}
