// SPDX-License-Identifier: BSD-2-Clause-Patent
// Staged as ErhaiTouch.c for a board whose board.toml has no [touch]: the menu takes the keys alone.
#include "Internal.h"

EFI_ABSOLUTE_POINTER_PROTOCOL *ErhaiEnsureTouchReady(UINTN *LoadMs)
{
    if (LoadMs != NULL) {
        *LoadMs = 0;
    }
    return NULL;
}

ERHAI_TOUCH_STATUS ErhaiTouchStep(EFI_ABSOLUTE_POINTER_PROTOCOL **OutTouch)
{
    if (OutTouch != NULL) {
        *OutTouch = NULL;
    }
    return ErhaiTouchFailed;
}

VOID ErhaiTouchRelease(VOID)
{
}
