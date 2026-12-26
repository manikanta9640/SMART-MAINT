"""Login and sign-up for SmartMaint. Create an admin with:  python auth.py"""
import getpass, hashlib, hmac, os, time
import streamlit as st
from db_config import get_connection, setting

ROLES = ("admin", "editor", "viewer")

def _hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)

def _find(conn, name):
    cur = conn.cursor()
    cur.execute("SELECT salt, pwd_hash, role FROM dbo.app_users WHERE username = ?", (name,))
    return cur.fetchone()

def _create(conn, name, pwd, role):
    """Return an error message, or None if the account was created."""
    if not (3 <= len(name) <= 50 and name.isascii() and name.isalnum()):
        return "Username must be 3 to 50 letters or numbers."
    if len(pwd) < 8:
        return "Password must be at least 8 characters."
    if _find(conn, name):
        return "That username is already taken."
    salt = os.urandom(16)
    conn.cursor().execute("INSERT INTO dbo.app_users VALUES (?, ?, ?, ?)",
                          (name, salt.hex(), _hash(pwd, salt).hex(), role))
    conn.commit()

def require_login(conn):
    """Show log in / sign up until the user signs in; return {name, role}."""
    if "user" not in st.session_state:
        # First admin comes from secrets, so no terminal is needed online
        admin, secret = setting("ADMIN_USERNAME"), setting("ADMIN_PASSWORD")
        if admin and secret and not _find(conn, admin):
            _create(conn, admin, secret, "admin")
        login_tab, signup_tab = st.tabs(["Log in", "Sign up"])
        with login_tab, st.form("login"):
            name = st.text_input("Username").strip()
            pwd = st.text_input("Password", type="password")
            if st.form_submit_button("Log in"):
                row = _find(conn, name)
                if row and hmac.compare_digest(_hash(pwd, bytes.fromhex(row[0])).hex(), row[1]):
                    st.session_state["user"] = {"name": name, "role": row[2]}
                    st.rerun()
                time.sleep(2)  # slows password guessing
                st.error("Wrong username or password.")
        with signup_tab, st.form("signup"):
            new_name = st.text_input("Choose a username").strip()
            new_pwd = st.text_input("Choose a password", type="password")
            again = st.text_input("Type the password again", type="password")
            if st.form_submit_button("Create account"):
                # New sign-ups can only view; never let the visitor pick a role
                error = "Passwords do not match." if new_pwd != again else _create(conn, new_name, new_pwd, "viewer")
                if error:
                    st.error(error)
                else:
                    st.success("Account created. Now use the Log in tab.")
        st.stop()
    user = st.session_state["user"]
    st.sidebar.write(f"Signed in: **{user['name']}** ({user['role']})")
    if st.sidebar.button("Log out"):
        st.session_state.clear()
        st.rerun()
    if user["role"] == "admin":
        with st.sidebar.expander("Manage user roles"):
            cur = conn.cursor()
            cur.execute("SELECT username FROM dbo.app_users ORDER BY username")
            others = [r[0] for r in cur.fetchall() if r[0] != user["name"]]
            who = st.selectbox("User", others, index=None)
            role = st.selectbox("New role", ROLES, index=2)
            if st.button("Change role") and who:
                cur.execute("UPDATE dbo.app_users SET role = ? WHERE username = ?", (role, who))
                conn.commit()
                st.success("Role changed. It applies at their next log in.")
    return user

def main():
    conn = get_connection()
    name = input("New username: ").strip()
    role = input("Role (admin/editor/viewer): ").strip().lower()
    pwd = getpass.getpass("Password (min 8 characters): ")
    error = "Invalid role." if role not in ROLES else _create(conn, name, pwd, role)
    conn.close()
    print(error or "User created.")

if __name__ == "__main__":
    main()
