/* Desktop entry for the installed native co-op client. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>
#include "launcher_target.h"

static const wchar_t *const settings[][2] = {
    {L"TOTK_MP", L"1"}, {L"TOTK_FIGURE_GBUF", L"0"}, {L"TOTK_MP_WORLD", L"1"},
    {L"TOTK_MP_WORLD_FIELD", L"1"}, {L"TOTK_MP_HOST_NATIVE_LIFE", L"1"},
    {L"TOTK_MODS_ORDER", L"PeerEquipment|NativeGuest|TKMM"}, {L"TOTK_SPAWN", L"CoopLinkProbe@4~4"},
    {L"TOTK_QA_NATIVE_GUEST", L"1"}, {L"TOTK_QA_NATIVE_INPUT", L"1"}, {L"TOTK_QA_NATIVE_ANIMATION", L"1"},
    {L"TOTK_QA_NATIVE_STEP", L"1"}, {L"TOTK_QA_NATIVE_RECONCILE", L"0"}, {L"TOTK_QA_NATIVE_GROUND", L"0"},
    {L"TOTK_QA_NATIVE_VELOCITY", L"0"}, {L"TOTK_QA_NATIVE_COMBAT_FACING", L"1"}, {L"TOTK_QA_NATIVE_LIFE", L"1"},
    {L"TOTK_QA_NATIVE_GUEST_LIFE_INIT", L"1"}, {L"TOTK_QA_HOST_AUTHORITY", L"1"}, {L"TOTK_QA_GUEST_DAMAGE", L"1"},
    {L"TOTK_QA_HOST_CONTACT", L"1"}, {L"TOTK_QA_MATERIAL_COUNT", L"0"}, {L"TOTK_QA_LIVE_OUTFIT", L"1"},
    {L"TOTK_QA_DRESSED_PROXY", L"1"}, {L"TOTK_QA_PERSONAL_MANIFEST", L"1"},
    {L"TOTK_QA_GUEST_HOST_ONLY_DAMAGE", L"1"}, {L"TOTK_MP_DUEL", L"0"}
};

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, wchar_t *arguments, int show) {
    (void)instance; (void)previous; (void)show;
    const wchar_t *game = INSTALL_DIR L"\\totk-native-a9977944.exe";
    const int probe = wcscmp(arguments, L"--probe-cfg") == 0;
    wchar_t probe_cmd[] = L"\"totk-native-a9977944.exe\" --probe-cfg";
    for (unsigned i = 0; i < sizeof settings / sizeof *settings; ++i)
        if (!SetEnvironmentVariableW(settings[i][0], settings[i][1])) return 1;
    if (!SetEnvironmentVariableW(L"TOTK_MODS_DIR", INSTALL_DIR L"\\mods")) return 1;
    STARTUPINFOW si = {.cb = sizeof si};
    PROCESS_INFORMATION child = {0};
    DWORD status = 0;
    if (!CreateProcessW(game, probe ? probe_cmd : NULL, NULL, NULL, FALSE, 0, NULL, INSTALL_DIR, &si, &child)) {
        if (!probe) MessageBoxW(NULL, L"Could not open the installed native co-op client.", L"TotK multiplayer", MB_ICONERROR);
        return 1;
    }
    CloseHandle(child.hThread);
    if (probe) {
        WaitForSingleObject(child.hProcess, INFINITE);
        if (!GetExitCodeProcess(child.hProcess, &status)) status = 1;
    }
    CloseHandle(child.hProcess);
    return (int)status;
}
