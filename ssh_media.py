"""Optional access to media APIs on a Windows host running Seerr in Docker.

Only the service and its API request are sent to the trusted SSH host.
Credentials remain in the host's existing application configuration.
"""
import base64
import json
import re
import subprocess


def call(host, service, path, method, body):
    if service not in ('Plex', 'Jellyfin', 'Sonarr', 'Radarr', 'Seerr', 'qBittorrent'):
        raise ValueError('Unsupported SSH service.')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', host):
        raise ValueError('Use a trusted OpenSSH host alias.')
    if not path.startswith('/') or path.startswith('//') or '\\' in path or '..' in path:
        raise ValueError('Invalid API path.')
    if service == 'qBittorrent' and path != '/torrents/info':
        raise ValueError('Only download status is supported.')
    if method != 'GET' and not (
        service in ('Sonarr', 'Radarr') and
        ((method == 'PUT' and re.fullmatch(r'/(movie|series)/\d+\?moveFiles=false', path))
         or (method == 'POST' and path == '/command'))
    ) and not (service == 'Seerr' and method == 'POST' and path == '/request'):
        raise ValueError('Unsupported remote operation.')
    payload = base64.b64encode(json.dumps(dict(service=service, path=path, method=method, body=body)).encode()).decode()
    script = r"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$payload='PAYLOAD'
$inputData=ConvertFrom-Json ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($payload)))
$service=$inputData.service
$path=$inputData.path
function Resolve-Container($override, $filter) {
    if ($override) {
        if ($override -notmatch '^[a-zA-Z0-9][a-zA-Z0-9_.-]*$') { throw 'Invalid container name.' }
        return $override
    }
    $containers = @(docker ps --filter "name=$filter" --format '{{.Names}}')
    if ($LASTEXITCODE -ne 0 -or $containers.Count -ne 1) {
        throw 'Expected exactly one matching container. Set the container name on the SSH host.'
    }
    return $containers[0]
}
if ($service -eq 'qBittorrent') {
    $container = Resolve-Container $env:SORTRR_FEED_CONTAINER 'homarr-feed'
} elseif ($service -ne 'Plex') {
    $container = Resolve-Container $env:SORTRR_SEERR_CONTAINER 'seerr'
}
if($service -eq 'qBittorrent'){
    $code=@'
import json,urllib.request as u
import sys
sys.path.insert(0,'/')
from feed import QBIT,KEY_FILE
req=u.Request(QBIT+'torrents/info',headers={'Authorization':'Bearer '+KEY_FILE.read_text().strip()})
with u.urlopen(req,timeout=10) as response:
    print(json.dumps([{k:j.get(k) for k in ('name','content_path','save_path','state','progress')} for j in json.load(response)]))
'@
    $encoded=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($code))
    docker exec $container python -c "exec(__import__('base64').b64decode('$encoded'))"
    if($LASTEXITCODE){exit 1}
}elseif($service -in 'Plex','Jellyfin'){
    $headers=@{Accept='application/json'}
    if($service -eq 'Plex'){
        $headers['X-Plex-Token']=(Get-ItemProperty 'HKCU:\Software\Plex, Inc.\Plex Media Server').PlexOnlineToken
        $base='http://127.0.0.1:32400'
    }else{
        $settings=docker exec $container cat /app/config/settings.json | Out-String | ConvertFrom-Json
        $headers['Authorization']='MediaBrowser Token="'+$settings.jellyfin.apiKey+'"'
        $base='http://127.0.0.1:8096'
    }
    $r=Invoke-WebRequest -UseBasicParsing -Uri ($base+$path) -MaximumRedirection 0 -Headers $headers -TimeoutSec 15
    if($r.Content -is [byte[]]){[Text.Encoding]::UTF8.GetString($r.Content)}else{$r.Content}
}else{
    $code=@'
const {service:name,path,method,body}=JSON.parse(Buffer.from(process.argv[1],'base64').toString());
const s=require('/app/config/settings.json');
const cfg=name==='Seerr'?s.main:s[name.toLowerCase()].find(x=>x.isDefault&&!x.is4k);
const base=name==='Seerr'?'http://127.0.0.1:5055/api/v1':
    (cfg.useSsl?'https':'http')+'://'+cfg.hostname+':'+cfg.port+(cfg.baseUrl||'')+'/api/v3';
const headers={'X-Api-Key':cfg.apiKey,'Content-Type':'application/json'};
fetch(base+path,{headers,method,body:body?JSON.stringify(body):undefined,redirect:'error',signal:AbortSignal.timeout(15000)})
.then(async r=>{if(!r.ok)throw Error();if(name==='Seerr' && path==='/settings/main'){console.log(JSON.stringify({authenticated:true}));return}console.log(await r.text())}).catch(()=>process.exitCode=1);
'@
    $encoded=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($code))
    docker exec $container node -e "eval(Buffer.from('$encoded','base64').toString())" $payload
    if($LASTEXITCODE){exit 1}
}
""".replace('PAYLOAD', payload)
    encoded = base64.b64encode(script.encode('utf-16le')).decode()
    try:
        result = subprocess.run(['ssh.exe', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
                                 '-o', 'StrictHostKeyChecking=yes', host,
                                 'powershell -NoProfile -NonInteractive -EncodedCommand ' + encoded],
                                capture_output=True, timeout=30, check=True,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return json.loads(result.stdout.decode('utf-8-sig'))
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ValueError(f'Could not reach {service} through SSH. Check the trusted host and service.') from None


def verify_seerr(host):
    return call(host, 'Seerr', '/settings/main', 'GET', None).get('authenticated') is True
