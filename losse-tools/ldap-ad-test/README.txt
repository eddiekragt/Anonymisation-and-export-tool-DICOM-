DICOM LDAP/AD CONNECTION TEST
(Nederlandse versie: LEESMIJ.txt)

This tool is separate from the anonymisation export and does not change any AD data.
It only performs DNS, TCP, StartTLS, bind and search operations.

Default configuration from the supplied screenshot:
- Server: ldap.example.invalid
- TLS: choose at start-up StartTLS on 389 or direct LDAPS on 636
- Realm: example.invalid
- Search base: DC=example,DC=invalid
- Login attribute: sAMAccountName
- Name fields: givenName and sn
- Group attribute: memberOf
- Direct groups: memberOf, the same basis as Get-ADUser
- Nested groups: server-side matching rule and local recursive LDAP lookup
- Certificate verification: off

Adjust these defaults in the param() block at the top of LDAP-TEST.ps1 or pass
them as parameters (-Server, -Realm, -SearchBase, -Port).

USAGE
1. Extract the ZIP on the server where the test should run.
2. Start START-LDAP-TEST.bat.
3. Enter an AD account and password in the Windows dialog.
4. Review the output and the file logs\ldap-test-*.log.

The password is not stored or logged. The test does log the account looked up,
the returned profile attributes, group memberships and certificate details.
Therefore use a protected folder for the logs.

GROUPS
After the user account, the test first shows the raw memberOf attribute and then
a sorted overview of direct and nested groups. This overview contains the
readable group name, any description and the full DN. The primary group
(usually Domain Users) is not always included in memberOf and may be kept outside
this chain by AD.

VERIFYING THE CERTIFICATE
Run from PowerShell:
  .\LDAP-TEST.ps1 -VerifyCertificate

If this fails but the default test succeeds, LDAP is usable but the certificate
chain or host name on the server is not yet trusted.

Non-interactive choice of TLS method:
  .\LDAP-TEST.ps1 -TlsMode StartTLS
  .\LDAP-TEST.ps1 -TlsMode LDAPS
