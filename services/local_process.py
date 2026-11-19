"""Bounded local subprocess execution with cleanup of owned child processes."""
import os,signal,subprocess


def run_local_process(args,timeout,env=None):
    process=subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
        text=True,encoding='utf-8',errors='replace',env=env,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),start_new_session=os.name!='nt')
    try:
        stdout,stderr=process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name=='nt':
            subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=15)
        else:
            try:os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:pass
        if process.poll() is None:process.kill()
        process.communicate()
        raise subprocess.TimeoutExpired(args,timeout) from None
    return subprocess.CompletedProcess(args,process.returncode,stdout,stderr)
