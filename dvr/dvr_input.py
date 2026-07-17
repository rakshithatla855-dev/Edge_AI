def get_dvr_details(skip_ip=False):
    if not skip_ip:
        ip = input("Enter DVR IP: ")
    else:
        ip = None

    user = input("Enter Username: ")
    pwd  = input("Enter Password: ")
    port = input("Enter RTSP Port: ")

    return ip, user, pwd, port
