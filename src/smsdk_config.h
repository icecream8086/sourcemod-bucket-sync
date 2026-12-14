#pragma once

#define SMEXT_CONF_NAME "Template Extension"
#define SMEXT_CONF_DESCRIPTION "SourceMod C++ extension template"
#define SMEXT_CONF_VERSION "1.0.1-beta"
#define SMEXT_CONF_AUTHOR "template"
#define SMEXT_CONF_URL "https://github.com/icecream8086/sourcemod-cpp-ext-template"
#define SMEXT_CONF_LOGTAG "TEMPLATE"
#define SMEXT_CONF_LICENSE "GPL"
#define SMEXT_CONF_DATESTRING __DATE__

// Optional SDK interfaces must be defined here (not in extension.cpp):
// smsdk_ext.cpp is a separate translation unit and must see the same macros.
#define SMEXT_ENABLE_PLAYERHELPERS


// Exposes the extension's main interface (required by SMEXT_LINK).
// SourceMod resolves this symbol with dlsym(); the extension is built with
// -fvisibility=hidden, so it must be explicitly exported.
#define SMEXT_LINK(name) \
    __attribute__((visibility("default"))) SDKExtension *g_pExtensionIface = name;
