#!/bin/sh
# This file configures the $PATH environment variable for a shell session.
#==============================================================================#
# Add a new directory to the front of the PATH environment variable if it was
# not already present.
#
# Arguments:
#  $1: The path to add. If it does not exist it will not be added.
#  $2 `-f`: add the path even if it does not exist.
#
# Ref: https://unix.stackexchange.com/a/124447
#==============================================================================#
add_path_front() {
    if [ -z "$1" ]; then
        echo "ERROR: Missing path to add"
        return 1
    fi

    if [ -d "$1" ] || [ "${2:-}" = "-f" ]; then
      case ":${PATH:=$1}:" in
          *:"$1":*)   ;;
          *) PATH="$1:$PATH"   ;;
      esac
    fi
}

#==============================================================================#
# Add a new directory to the end of the PATH environment variable if it was not
# already present.
#
# Arguments:
#  $1: The path to add. If it does not exist it will not be added.
#  $2 `-f`: add the path even if it does not exist.
#==============================================================================#
add_path_back() {
    if [ -z "$1" ]; then
        echo "ERROR: Missing path to add"
        return 1
    fi
    
    if [ -d "$1" ] || [ "${2:-}" = "-f" ]; then
      case ":${PATH:=$1}:" in
          *:"$1":*)   ;;
          *) PATH="$PATH:$1"   ;;
      esac
    fi
}

#==============================================================================#
# Remove duplicate PATH entries, keeping the first occurrence of each.
#
# System and per-machine rc files often re-add directories that are already in
# PATH. bash calls this at the end of .bashrc; zsh keeps PATH unique with
# `typeset -U` in .zshenv instead.
#==============================================================================#
dedupe_path() {
  # Split only on colons. Empty entries mean the current directory, and
  # glob characters in a directory name must stay literal.
  _remaining=$PATH:
  _new=""
  while [ -n "$_remaining" ]; do
    _dir=${_remaining%%:*}
    _remaining=${_remaining#*:}
    case ":$_new" in
      *:"$_dir":*) ;;
      *) _new="$_new$_dir:" ;;
    esac
  done
  PATH=${_new%:}
  unset _new _remaining _dir
}

# Some tools like to install to .local/bin
add_path_back "$HOME/.local/bin" -f

# The rust tool 'cargo' install binaries to the user's home directory.
# (prepended in case cargo needs to override system installed rustc).
add_path_back "$HOME/.cargo/bin"

# UV installs tools to the user's home directory as well.
add_path_back "$HOME/.local/share/uv/tools"

# Support default Homebrew installations as well as installations to $HOME.
if [ "$(uname)" = "Darwin" ]; then
  add_path_front "/opt/homebrew/bin" -f
  add_path_front "$HOME/.homebrew/bin"
  add_path_front "$HOME/.homebrew/sbin"
fi

# Dotfiles scripts (this will override ~/homebrew).
add_path_back "$S_DOTFILE_ROOT/bin"
