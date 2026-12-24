static char* scar_repr_str(const char* s) {
    /* A str inside another value (Vec, Map, Some/Ok/Err, struct), as it is
       written in SCAR: always in double quotes, with the lexer's five escape
       sequences (\\, \", \n, \t, \r). Same as the interpreter's
       scar_repr_str. */
    size_t len = strlen(s);
    char* buf = scar_malloc(len * 2 + 3);
    size_t j = 0;
    buf[j++] = '"';
    for (size_t i = 0; i < len; i++) {
        char c = s[i];
        if (c == '"' || c == '\\') { buf[j++] = '\\'; buf[j++] = c; continue; }
        if (c == '\n') { buf[j++] = '\\'; buf[j++] = 'n'; continue; }
        if (c == '\t') { buf[j++] = '\\'; buf[j++] = 't'; continue; }
        if (c == '\r') { buf[j++] = '\\'; buf[j++] = 'r'; continue; }
        buf[j++] = c;
    }
    buf[j++] = '"';
    buf[j] = '\0';
    return buf;
}
