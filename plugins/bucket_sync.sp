#pragma semicolon 1
#pragma newdecls required

#include <sourcemod>

public Plugin myinfo =
{
    name = "Bucket Sync",
    author = "icecream8086",
    description = "Explicit empty-server asset sync from object storage",
    version = "1.0.0-beta",
    url = ""
};

native int BucketSync_Start(int force);
native int BucketSync_StartKey(int force, const char[] key);
native int BucketSync_Cancel();
native int BucketSync_Status(char[] buffer, int maxlen);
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

Handle g_WatchTimer = null;
int g_WatchClient = 0;

public void OnPluginEnd()
{
    if (g_WatchTimer != null)
    {
        KillTimer(g_WatchTimer);
        g_WatchTimer = null;
    }
}

public void OnPluginStart()
{
    RegServerCmd("sync", Command_SyncServer,
                 "sync | sync force | sync cancel | sync help");
    RegConsoleCmd("sm_sync", Command_Sync,
                  "sync | sync force | sync cancel | sync help", ADMFLAG_CONFIG);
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
        ReplyToCommand(client, "  sync                          reread config; sync all if empty");
        ReplyToCommand(client, "  sync force                    reread; ignore empty/player gate");
        ReplyToCommand(client, "  sync map <key|file[,..]>      reread; sync selected entries");
        ReplyToCommand(client, "  sync cancel | stop            cancel and keep partial files");
        ReplyToCommand(client, "  sync clean [key]              remove .part/.bitmap/.sha256");
        ReplyToCommand(client, "  sync prune [dest]             remove target files by dest");
        ReplyToCommand(client, "  sync status [key]             overall + per-entry status");
        ReplyToCommand(client, "  sync watch status             poll full status every 2s");
        ReplyToCommand(client, "  sync watch stop | off         stop the status poll");
        ReplyToCommand(client, "  sync reload                   reread config without syncing");
        ReplyToCommand(client, "  sync resetconf yes do as i say  reset config templates (destructive)");
        ReplyToCommand(client, "  sync help                     this text");
        ReplyToCommand(client, "[bucket-sync] config: addons/sourcemod/configs/bucket_sync.toml");
        return Plugin_Handled;
    }

    if (StrEqual(arg, "cancel", false) || StrEqual(arg, "stop", false))
    {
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
        int result = BucketSync_StartKey(0, arg2);
        if (result == 1)
            ReplyToCommand(client, "[bucket-sync] started map(s): %s", arg2);
        else if (result == 2)
            ReplyToCommand(client, "[bucket-sync] already running");
        else if (result == 0)
            ReplyToCommand(client, "[bucket-sync] refused: players are on the server (use sync force)");
        else
            ReplyToCommand(client, "[bucket-sync] start failed; check the server log");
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

    StartSync(client, 0);
    return Plugin_Handled;
}

void StartSync(int client, int force)
{
    int result = BucketSync_Start(force);
    if (result == 1)
    {
        ReplyToCommand(client, "[bucket-sync] started%s",
                       force != 0 ? " (forced)" : "");
        return;
    }
    if (result == 2)
    {
        ReplyToCommand(client, "[bucket-sync] already running");
        PrintStatus(client);
        return;
    }
    if (result == 0)
    {
        ReplyToCommand(client, "[bucket-sync] refused: players are on the server (use sync force)");
        return;
    }
    ReplyToCommand(client, "[bucket-sync] start failed; check the SourceMod error log");
}

void PrintStatus(int client)
{
    char status[1024];
    BucketSync_Status(status, sizeof(status));
    ReplyToCommand(client, "%s", status);
}

void PrintFullStatus(int client)
{
    PrintStatus(client);
    char line[512];
    int count = BucketSync_FileCount();
    for (int i = 0; i < count; ++i)
    {
        line[0] = '\0';
        if (BucketSync_FileStatus(i, line, sizeof(line)) != 0)
            ReplyToCommand(client, "%s", line);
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
    PrintFullStatus(g_WatchClient);
    return Plugin_Continue;
}

