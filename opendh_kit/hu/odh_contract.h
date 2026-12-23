/* SPDX-FileCopyrightText: 2026 OpenDH Contributors */
/* SPDX-License-Identifier: Apache-2.0 OR MIT */
/* odh_contract.h - versions and exit codes of the OpenDH app contract (opendh_kit/README.md). */
#ifndef ODH_CONTRACT_H
#define ODH_CONTRACT_H

#define ODH_KIT_VERSION "0.2.0"

#define ODH_LIFECYCLE_VERSION_MAJOR 1
#define ODH_LIFECYCLE_VERSION_MINOR 0
#define ODH_EXIT_BACK     0   /* return to whoever started us                          */
#define ODH_EXIT_ERROR    1   /* failed; the caller may show the error                 */
#define ODH_EXIT_FACTORY 20   /* HOME, factory button, camera or factory screen: the
                               * caller must NOT come back over the factory screen     */

#endif
