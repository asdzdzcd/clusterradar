// Amazon Cognito sign-in (SRP: the password never leaves the browser in plain form).
// VITE_AUTH_MODE=disabled skips it for local development against AUTH_MODE=disabled.

import {
  AuthenticationDetails,
  CognitoUser,
  CognitoUserPool,
  type CognitoUserSession,
} from "amazon-cognito-identity-js";

export const authDisabled = import.meta.env.VITE_AUTH_MODE === "disabled";

const pool = authDisabled
  ? null
  : new CognitoUserPool({
      UserPoolId: import.meta.env.VITE_COGNITO_USER_POOL_ID ?? "",
      ClientId: import.meta.env.VITE_COGNITO_CLIENT_ID ?? "",
    });

export type SignInResult = { kind: "signed-in" } | { kind: "new-password-required"; user: CognitoUser };

export function signIn(email: string, password: string): Promise<SignInResult> {
  if (!pool) return Promise.resolve({ kind: "signed-in" });
  const user = new CognitoUser({ Username: email, Pool: pool });
  return new Promise((resolve, reject) => {
    user.authenticateUser(new AuthenticationDetails({ Username: email, Password: password }), {
      onSuccess: () => resolve({ kind: "signed-in" }),
      onFailure: (error: Error) => reject(error),
      // Analysts are created by an admin with a temporary password.
      newPasswordRequired: () => resolve({ kind: "new-password-required", user }),
    });
  });
}

export function completeNewPassword(user: CognitoUser, newPassword: string): Promise<void> {
  return new Promise((resolve, reject) => {
    user.completeNewPasswordChallenge(newPassword, {}, {
      onSuccess: () => resolve(),
      onFailure: (error: Error) => reject(error),
    });
  });
}

/** Current ID token, refreshed by the SDK when it has expired. Null when signed out. */
export function getIdToken(): Promise<string | null> {
  const user = pool?.getCurrentUser();
  if (!user) return Promise.resolve(null);
  return new Promise((resolve) => {
    user.getSession((error: Error | null, session: CognitoUserSession | null) => {
      resolve(!error && session?.isValid() ? session.getIdToken().getJwtToken() : null);
    });
  });
}

export function currentEmail(): Promise<string | null> {
  if (authDisabled) return Promise.resolve("local development");
  return getIdToken().then((token) => {
    if (!token) return null;
    const payload = JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
    return typeof payload.email === "string" ? payload.email : null;
  });
}

export function signOut(): void {
  pool?.getCurrentUser()?.signOut();
}
