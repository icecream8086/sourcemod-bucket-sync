#pragma semicolon 1
#pragma newdecls required

#include <sourcemod>

public Plugin myinfo =
{
    name = "Bucket Sync",
    author = "icecream8086",
    description = "Explicit empty-server asset sync from object storage",
    version = "1.0.2-alpha",
    url = ""
};

native int BucketSync_Start(int force);
native int BucketSync_StartKey(int force, const char[] key);
native int BucketSync_Cancel();
native int BucketSync_Status(char[] buffer, int maxlen);
native int BucketSync_CurrentStatus(char[] buffer, int maxlen);
native int BucketSync_State();
native int BucketSync_Reload();
native int BucketSync_HasPlayers();
native int BucketSync_Clean();
native int BucketSync_CleanKey(const char[] key);
native int BucketSync_FileCount();
native int BucketSync_FileIndex(const char[] key);
native int BucketSync_FileStatus(int index, char[] buffer, int maxlen);
native int BucketSync_Prune();
native int BucketSync_PruneKey(const char[] key);
native int BucketSync_LastError(char[] buffer, int maxlen);
native int BucketSync_ResetConf();
native int BucketSync_IdleSeconds();

#define PENDING_NONE 0
#define PENDING_ALL  1
#define PENDING_MAP  2

#define SYNC_IDLE       0
#define SYNC_RUNNING    1
#define SYNC_CANCELLING 2
#define SYNC_PAUSED     3
#define SYNC_COMPLETED  4
#define SYNC_FAILED     5

Handle g_WatchTimer = null;
int g_WatchClient = 0;

Handle g_PendingTimer = null;
int g_PendingClient = 0;
int g_PendingMode = PENDING_NONE;
char g_PendingKeys[512];
float g_PendingDeadline = 0.0;

bool g_RealClient[MAXPLAYERS + 1];
float g_LastHumanLeft = 0.0;

public void OnPluginEnd()
{
    if (g_WatchTimer != null)
    {
        KillTimer(g_WatchTimer);
        g_WatchTimer = null;
    }
    if (g_PendingTimer != null)
    {
        KillTimer(g_PendingTimer);
        g_PendingTimer = null;
    }
}

public void OnMapStart()
{
    // TIMER_FLAG_NO_MAPCHANGE already killed the old timer; drop the state so
    // a stale pending sync never fires on the next map.
    g_PendingTimer = null;
    g_PendingClient = 0;
    g_PendingMode = PENDING_NONE;
    g_PendingKeys[0] = '\0';
    g_PendingDeadline = 0.0;
}

public void OnPluginStart()
{
    RegServerCmd("sync", Command_SyncServer,
                 "sync | sync force | sync cancel | sync help");
    RegConsoleCmd("sm_sync", Command_Sync,
                  "sync | sync map | sync cancel | sync help", ADMFLAG_CONFIG);

    // Late load: remember humans that were already connected.
    for (int i = 1; i <= MaxClients; ++i)
    {
        if (IsClientConnected(i) && IsHumanClient(i))
            g_RealClient[i] = true;
    }
}

bool IsHumanClient(int client)
{
    if (client <= 0 || client > MaxClients)
        return false;
    return !IsFakeClient(client) && !IsClientSourceTV(client) && !IsClientReplay(client);
}

bool HasHumans()
{
    for (int i = 1; i <= MaxClients; ++i)
    {
        if (g_RealClient[i] && IsClientConnected(i))
            return true;
    }
    return false;
}

float IdleElapsed()
{
    if (g_LastHumanLeft <= 0.0)
        return 1.0e9;
    return GetGameTime() - g_LastHumanLeft;
}

float PendingRemaining()
{
    float remaining = g_PendingDeadline - GetGameTime();
    return remaining > 0.0 ? remaining : 0.0;
}

public void OnClientConnected(int client)
{
    if (!IsHumanClient(client))
        return;
    g_RealClient[client] = true;
    if (g_PendingTimer != null)
        AbortPending("a player connected");
}

public void OnClientDisconnected(int client)
{
    if (client <= 0 || client > MaxClients || !g_RealClient[client])
        return;
    g_RealClient[client] = false;
    g_LastHumanLeft = GetGameTime();
}

public void OnClientPutInServer(int client)
{
    // Connection order can vary; this keeps the delay line honest when the
    // client becomes a real in-game player after the connect callback.
    if (IsHumanClient(client))
        g_RealClient[client] = true;
}

void AbortPending(const char[] reason)
{
    if (g_PendingTimer == null)
        return;
    KillTimer(g_PendingTimer);
    g_PendingTimer = null;

    int client = g_PendingClient;
    g_PendingClient = 0;
    g_PendingMode = PENDING_NONE;
    g_PendingKeys[0] = '\0';
    g_PendingDeadline = 0.0;

    PrintToServer("[bucket-sync] pending sync cancelled: %s", reason);
    if (client > 0 && IsClientConnected(client))
        ReplyToCommand(client, "[bucket-sync] pending sync cancelled: %s", reason);
}

void ArmPending(int client, int mode, const char[] keys, float remaining)
{
    g_PendingClient = client;
    g_PendingMode = mode;
    strcopy(g_PendingKeys, sizeof(g_PendingKeys), keys);
    g_PendingDeadline = GetGameTime() + remaining;
    g_PendingTimer = CreateTimer(remaining, Timer_PendingStart, 0, TIMER_FLAG_NO_MAPCHANGE);
}

// Returns true when the delay line consumed the command.
bool WaitForDelayLine(int client, int mode, const char[] keys)
{
    if (g_PendingTimer != null)
    {
        ReplyToCommand(client,
                       "[bucket-sync] already waiting: %.0fs remaining before start",
                       PendingRemaining());
        return true;
    }
    if (HasHumans())
    {
        ReplyToCommand(client,
                       "[bucket-sync] refused: players are on the server (use sync force)");
        return true;
    }

    int idle = BucketSync_IdleSeconds();
    if (idle <= 0)
        return false;

    float elapsed = IdleElapsed();
    if (elapsed >= float(idle))
        return false;

    float remaining = float(idle) - elapsed;
    ArmPending(client, mode, keys, remaining);
    ReplyToCommand(client,
                   "[bucket-sync] waiting %.0fs before starting (last player left %.0fs ago; idle_seconds=%d)",
                   remaining, elapsed, idle);
    PrintToServer("[bucket-sync] sync armed: waiting %.0fs (idle_seconds=%d)",
                  remaining, idle);
    return true;
}

public Action Timer_PendingStart(Handle timer)
{
    if (timer != g_PendingTimer)
        return Plugin_Stop;

    g_PendingTimer = null;
    int client = g_PendingClient;
    int mode = g_PendingMode;
    char keys[512];
    strcopy(keys, sizeof(keys), g_PendingKeys);
    g_PendingClient = 0;
    g_PendingMode = PENDING_NONE;
    g_PendingKeys[0] = '\0';
    g_PendingDeadline = 0.0;

    if (HasHumans())
    {
        PrintToServer("[bucket-sync] pending sync cancelled: a player connected");
        if (client > 0 && IsClientConnected(client))
            ReplyToCommand(client,
                           "[bucket-sync] pending sync cancelled: a player connected");
        return Plugin_Stop;
    }

    int result = (mode == PENDING_MAP) ? BucketSync_StartKey(0, keys)
                                       : BucketSync_Start(0);
    if (mode == PENDING_MAP)
        ReplyMapStart(client, result, keys);
    else
        ReplyStart(client, result, false);
    return Plugin_Stop;
}

public Action Command_SyncServer(int args)
{
    return HandleSync(0, args, true);
}

public Action Command_Sync(int client, int args)
{
    return HandleSync(client, args, false);
}

Action HandleSync(int client, int args, bool server_console)
{
    char arg[32];
    char arg2[512];
    GetCmdArg(1, arg, sizeof(arg));
    GetCmdArg(2, arg2, sizeof(arg2));
    // SourceMod splits on spaces; rejoin the remaining tokens so object keys
    // like "maps/map_Monte Grande City2.vpk" survive.
    for (int i = 3; i <= args; ++i)
    {
        char part[256];
        GetCmdArg(i, part, sizeof(part));
        StrCat(arg2, sizeof(arg2), " ");
        StrCat(arg2, sizeof(arg2), part);
    }

    if (StrEqual(arg, "help", false) || StrEqual(arg, "?", false))
    {
        ReplyToCommand(client, "[bucket-sync] commands (console / sm_sync admin):");
        ReplyToCommand(client, "  sync                          wait out idle_seconds, then sync all if empty");
        ReplyToCommand(client, "  sync force                    server console only; ignore delay/gate; run the queue to the end");
        ReplyToCommand(client, "  sync map <key|file[,..]>      same delay/gate; sync selected entries");
        ReplyToCommand(client, "  sync cancel | stop            cancel a pending wait or the running sync; keep partial files");
        ReplyToCommand(client, "  sync clean [key]              remove .part/.bitmap/.sha256/.durable");
        ReplyToCommand(client, "  sync prune [dest]             remove target files by dest");
        ReplyToCommand(client, "  sync status [key]             overall + per-entry status");
        ReplyToCommand(client, "  sync watch status             poll full status every 2s");
        ReplyToCommand(client, "  sync watch stop | off         stop the status poll");
        ReplyToCommand(client, "  sync reload                   reread config without syncing");
        ReplyToCommand(client, "  sync resetconf yes do as i say  reset config templates (destructive)");
        ReplyToCommand(client, "  sync help                     this text");
        ReplyToCommand(client, "[bucket-sync] config: addons/sourcemod/configs/bucket_sync.toml");
        ReplyToCommand(client, "[bucket-sync] idle_seconds is the delay line after the last real player leaves");
        return Plugin_Handled;
    }

    if (StrEqual(arg, "cancel", false) || StrEqual(arg, "stop", false))
    {
        AbortPending("sync cancel");
        BucketSync_Cancel();
        ReplyToCommand(client, "[bucket-sync] cancel requested");
        return Plugin_Handled;
    }

    if (StrEqual(arg, "clean", false) || StrEqual(arg, "cleanup", false))
    {
        int queued = arg2[0] != '\0' ? BucketSync_CleanKey(arg2) : BucketSync_Clean();
        if (queued < 0)
            ReplyToCommand(client, "[bucket-sync] clean refused: sync is running");
        else
            ReplyToCommand(client, "[bucket-sync] clean queued; see server log");
        return Plugin_Handled;
    }

    if (StrEqual(arg, "prune", false))
    {
        int queued = arg2[0] != '\0' ? BucketSync_PruneKey(arg2) : BucketSync_Prune();
        if (queued < 0)
            ReplyToCommand(client, "[bucket-sync] prune refused: sync is running");
        else
            ReplyToCommand(client, "[bucket-sync] prune queued; see server log");
        return Plugin_Handled;
    }

    if (StrEqual(arg, "map", false))
    {
        if (arg2[0] == '\0')
        {
            ReplyToCommand(client, "[bucket-sync] usage: sync map <key[,key...]>");
            return Plugin_Handled;
        }
        if (!WaitForDelayLine(client, PENDING_MAP, arg2))
        {
            int result = BucketSync_StartKey(0, arg2);
            ReplyMapStart(client, result, arg2);
        }
        return Plugin_Handled;
    }

    if (StrEqual(arg, "watch", false))
    {
        if (StrEqual(arg2, "off", false) || StrEqual(arg2, "stop", false) ||
            StrEqual(arg2, "status stop", false) || StrEqual(arg2, "status off", false))
        {
            if (g_WatchTimer != null)
            {
                KillTimer(g_WatchTimer);
                g_WatchTimer = null;
            }
            ReplyToCommand(client, "[bucket-sync] status watch stopped");
            return Plugin_Handled;
        }
        if (!StrEqual(arg2, "status", false))
        {
            ReplyToCommand(client, "[bucket-sync] usage: sync watch status | sync watch off");
            return Plugin_Handled;
        }
        if (g_WatchTimer != null)
            KillTimer(g_WatchTimer);
        g_WatchClient = client;
        g_WatchTimer = CreateTimer(2.0, Timer_WatchStatus, 0, TIMER_REPEAT);
        ReplyToCommand(client, "[bucket-sync] status watch started (2s)");
        return Plugin_Handled;
    }

    if (StrEqual(arg, "resetconf", false))
    {
        if (args != 6 || !StrEqual(arg2, "yes do as i say", false))
        {
            ReplyToCommand(client,
                           "[bucket-sync] refused: use exactly 'sync resetconf yes do as i say'");
            return Plugin_Handled;
        }
        int result = BucketSync_ResetConf();
        if (result > 0)
            ReplyToCommand(client, "[bucket-sync] resetconf queued; config templates will be rewritten");
        else
            ReplyToCommand(client, "[bucket-sync] resetconf failed (sync running or worker unavailable)");
        return Plugin_Handled;
    }

    if (StrEqual(arg, "reload", false))
    {
        int result = BucketSync_Reload();
        if (result > 0)
            ReplyToCommand(client, "[bucket-sync] config reload queued");
        else
            ReplyToCommand(client, "[bucket-sync] config reload failed");
        return Plugin_Handled;
    }

    if (StrEqual(arg, "force", false))
    {
        if (!server_console && client != 0)
        {
            ReplyToCommand(client,
                           "[bucket-sync] refused: sync force is server-console only");
            return Plugin_Handled;
        }
        AbortPending("forced sync started");
        StartSync(client, 1);
        return Plugin_Handled;
    }

    if (arg[0] != '\0' && !StrEqual(arg, "status", false))
    {
        ReplyToCommand(client, "[bucket-sync] unknown argument '%s'; try sync help", arg);
        return Plugin_Handled;
    }

    if (StrEqual(arg, "status", false))
    {
        if (arg2[0] == '\0')
        {
            PrintFullStatus(client);
        }
        else
        {
            int only = BucketSync_FileIndex(arg2);
            if (only < 0)
            {
                ReplyToCommand(client, "[bucket-sync] no configured entry matches '%s'", arg2);
            }
            else
            {
                PrintStatus(client);
                char line[512];
                line[0] = '\0';
                if (BucketSync_FileStatus(only, line, sizeof(line)) != 0)
                    ReplyToCommand(client, "%s", line);
            }
        }
        return Plugin_Handled;
    }

    if (!WaitForDelayLine(client, PENDING_ALL, ""))
        StartSync(client, 0);
    return Plugin_Handled;
}

void StartSync(int client, int force)
{
    int result = BucketSync_Start(force);
    ReplyStart(client, result, force != 0);
}

void ReplyLastError(int client, const char[] prefix)
{
    char error[256];
    error[0] = '\0';
    BucketSync_LastError(error, sizeof(error));
    if (error[0] != '\0')
        ReplyToCommand(client, "[bucket-sync] %s: %s", prefix, error);
    else
        ReplyToCommand(client, "[bucket-sync] %s; check the server log", prefix);
}

void ReplyStart(int client, int result, bool force)
{
    if (result == 1)
    {
        if (force)
            ReplyToCommand(client, "[bucket-sync] started (forced)");
        else
            ReplyToCommand(client, "[bucket-sync] started");
        return;
    }
    if (result == 2)
    {
        ReplyToCommand(client, "[bucket-sync] busy: another sync, cancellation or maintenance is in progress");
        PrintStatus(client);
        return;
    }
    if (result == 3)
    {
        ReplyLastError(client, "config rejected");
        return;
    }
    if (result == 0)
    {
        ReplyToCommand(client, "[bucket-sync] refused: players are on the server (use sync force)");
        return;
    }
    ReplyToCommand(client, "[bucket-sync] start failed; check the SourceMod error log");
}

void ReplyMapStart(int client, int result, const char[] keys)
{
    if (result == 1)
    {
        ReplyToCommand(client, "[bucket-sync] started map(s): %s", keys);
        return;
    }
    if (result == 2)
    {
        ReplyToCommand(client, "[bucket-sync] busy: another sync, cancellation or maintenance is in progress");
        PrintStatus(client);
        return;
    }
    if (result == 3)
    {
        ReplyLastError(client, "map selection/config rejected");
        return;
    }
    if (result == 0)
    {
        ReplyToCommand(client, "[bucket-sync] refused: players are on the server (use sync force for all entries)");
        return;
    }
    ReplyToCommand(client, "[bucket-sync] start failed; check the server log");
}

void PrintStatus(int client)
{
    if (g_PendingTimer != null)
    {
        char mode[16];
        if (g_PendingMode == PENDING_MAP)
            strcopy(mode, sizeof(mode), "sync map");
        else
            strcopy(mode, sizeof(mode), "sync");
        ReplyToCommand(client,
                       "[bucket-sync] waiting: %.0fs remaining before start (idle_seconds=%d, armed by %s)",
                       PendingRemaining(), BucketSync_IdleSeconds(), mode);
    }
    char status[1024];
    BucketSync_Status(status, sizeof(status));
    ReplyToCommand(client, "%s", status);
    char current[512];
    current[0] = '\0';
    BucketSync_CurrentStatus(current, sizeof(current));
    if (current[0] != '\0')
        ReplyToCommand(client, "%s", current);
}

void PrintFullStatus(int client)
{
    PrintStatus(client);
    char line[512];
    int count = BucketSync_FileCount();
    ReplyToCommand(client, "[bucket-sync] entries: %d", count);
    if (count == 0)
    {
        ReplyToCommand(client, "[bucket-sync] no configured entries");
    }
    else
    {
        for (int i = 0; i < count; ++i)
        {
            line[0] = '\0';
            if (BucketSync_FileStatus(i, line, sizeof(line)) != 0)
                ReplyToCommand(client, "  %s", line);
        }
    }
    char error[256];
    error[0] = '\0';
    BucketSync_LastError(error, sizeof(error));
    if (error[0] != '\0')
        ReplyToCommand(client, "[bucket-sync] last error: %s", error);
}

public Action Timer_WatchStatus(Handle timer)
{
    if (g_WatchTimer != timer)
        return Plugin_Stop;
    if (g_WatchClient > 0 && !IsClientConnected(g_WatchClient))
    {
        KillTimer(g_WatchTimer);
        g_WatchTimer = null;
        return Plugin_Stop;
    }

    PrintStatus(g_WatchClient);

    int state = BucketSync_State();
    bool finished = (state == SYNC_COMPLETED || state == SYNC_FAILED);
    bool idle = (state == SYNC_IDLE && g_PendingTimer == null);
    if (finished || idle)
    {
        KillTimer(g_WatchTimer);
        g_WatchTimer = null;
        if (finished)
        {
            if (state == SYNC_FAILED)
                ReplyLastError(g_WatchClient, "sync failed");
            else
                ReplyToCommand(g_WatchClient,
                               "[bucket-sync] watch stopped: sync completed");
        }
        else
        {
            ReplyToCommand(g_WatchClient,
                           "[bucket-sync] watch stopped: idle");
        }
        return Plugin_Stop;
    }
    return Plugin_Continue;
}
